const {
  app,
  BrowserWindow,
  Tray,
  Menu,
  globalShortcut,
  ipcMain,
  nativeImage,
  Notification,
  screen,
} = require('electron');
const path = require('path');
const fs = require('fs');
const crypto = require('crypto');
const { spawn, execFile } = require('child_process');
const { physicalToOverlayDip, rectToOverlayDip } = require('./coord_utils');

const PROJECT_ROOT = path.resolve(__dirname, '..');
const UI_INDEX_PATH = path.join(PROJECT_ROOT, 'ui', 'index.html');
const OVERLAY_HTML_PATH = path.join(__dirname, 'overlay.html');
const OVERLAY_PRELOAD_PATH = path.join(__dirname, 'overlay_preload.js');
const ICON_PATH = path.join(__dirname, 'jarvis.ico');
const TRAY_ICON_PATH = path.join(__dirname, 'tray.png');
const PRELOAD_PATH = path.join(__dirname, 'preload.js');
const LOG_PATH = path.join(__dirname, 'backend.log');
const PREV_LOG_PATH = path.join(__dirname, 'backend.prev.log');
const MAX_LOG_BYTES = 5 * 1024 * 1024;
const WS_HOST = '127.0.0.1';
const OVERLAY_IDLE_HIDE_MS = 2600;

// Single-instance lock must run before spawning backend or creating windows.
const gotSingleInstanceLock = app.requestSingleInstanceLock();
if (!gotSingleInstanceLock) {
  try {
    fs.appendFileSync(LOG_PATH, `[desktop] Second instance exited (${new Date().toISOString()}).\n`, 'utf8');
  } catch (_) {}
  app.quit();
  app.exit(0);
}

// Keep Chromium's GPU/SwiftShader child process functional on Windows ARM64 even when
// installed outside Program Files (where LPAC ACLs may be absent on D:\...).
app.commandLine.appendSwitch('disable-gpu-sandbox');
app.commandLine.appendSwitch('enable-unsafe-swiftshader');
app.setAppUserModelId('com.jarvis.companion');

process.on('uncaughtException', (err) => {
  try {
    fs.appendFileSync(LOG_PATH, `[desktop FATAL uncaughtException] ${err?.stack || err}\n`, 'utf8');
  } catch (_) {}
});

process.on('unhandledRejection', (reason) => {
  try {
    fs.appendFileSync(LOG_PATH, `[desktop FATAL unhandledRejection] ${reason?.stack || reason}\n`, 'utf8');
  } catch (_) {}
});

let mainWindow = null;
let tray = null;
let trayCreated = false;
let backendProc = null;
let backendExited = false;
let logStream = null;
let logBytesWritten = 0;
let powerMode = 'active'; // 'active' | 'idle'
let isQuitting = false;
let isTransitioningToTray = false;
let quitPromise = null;

// Ephemeral authenticated IPC state (never logged or written to disk)
let ipcConfig = null; // { port, token, url }
let hostWs = null;
let hostWsReconnectTimer = null;
let hostWsAttempts = 0;

// Per-display transparent click-through cursor overlay windows
const overlayWindows = new Map(); // displayId -> { win, display, hideTimer }

function initLogStream() {
  try {
    if (fs.existsSync(LOG_PATH)) {
      try { fs.copyFileSync(LOG_PATH, PREV_LOG_PATH); } catch (_) {}
    }
    fs.writeFileSync(LOG_PATH, `=== JARVIS Desktop Host started at ${new Date().toISOString()} ===\n`, 'utf8');
    logBytesWritten = 0;
    logStream = fs.createWriteStream(LOG_PATH, { flags: 'a', encoding: 'utf8' });
    logStream.on('error', () => {});
  } catch (_) {
    logStream = null;
  }
}

function writeLog(chunk) {
  if (!logStream) return;
  try {
    const text = typeof chunk === 'string' ? chunk : chunk.toString('utf8');
    const byteLen = Buffer.byteLength(text, 'utf8');
    if (logBytesWritten + byteLen > MAX_LOG_BYTES) {
      logStream.end();
      fs.writeFileSync(LOG_PATH, `=== Log rotated at ${new Date().toISOString()} ===\n`, 'utf8');
      logBytesWritten = 0;
      logStream = fs.createWriteStream(LOG_PATH, { flags: 'a', encoding: 'utf8' });
      logStream.on('error', () => {});
    }
    logStream.write(text);
    logBytesWritten += byteLen;
  } catch (_) {}
}

function closeLogStream() {
  if (logStream) {
    try {
      logStream.end();
    } catch (_) {}
    logStream = null;
  }
}

function sendToRenderer(channel, payload) {
  if (mainWindow && !mainWindow.isDestroyed() && !mainWindow.webContents.isDestroyed()) {
    try {
      mainWindow.webContents.send(channel, payload);
    } catch (_) {}
  }
}

function buildIpcConfig(port, token) {
  const safePort = Number(port);
  const safeToken = String(token || '').trim();
  if (!Number.isInteger(safePort) || safePort <= 0 || !safeToken) return null;
  return {
    port: safePort,
    token: safeToken,
    url: `ws://${WS_HOST}:${safePort}/?token=${encodeURIComponent(safeToken)}&role=ui`,
  };
}

function setIpcReady(port, token) {
  const cfg = buildIpcConfig(port, token);
  if (!cfg) return;
  ipcConfig = cfg;
  writeLog(`[desktop] Local IPC ready on ${WS_HOST}:${cfg.port}\n`);
  sendToRenderer('jarvis:ipc-ready', cfg);
  connectHostWebSocket();
}

function setPowerMode(nextMode) {
  if (powerMode !== nextMode) {
    powerMode = nextMode;
  }
  sendToRenderer('jarvis:power-mode', powerMode);
}

function updateTrayMenu() {
  if (!trayCreated || !tray || tray.isDestroyed()) return;
  const alwaysOnTop = !!(mainWindow && !mainWindow.isDestroyed() && mainWindow.isAlwaysOnTop());
  const template = [
    {
      label: 'Show / Restore JARVIS',
      click: () => exitTrayIdle(true),
    },
    ...(trayCreated
      ? [
          {
            label: 'Hide to Tray (Idle Mode)',
            click: () => enterTrayIdle(),
          },
        ]
      : []),
    {
      label: 'Always on Top',
      type: 'checkbox',
      checked: alwaysOnTop,
      click: (menuItem) => {
        setAlwaysOnTopState(Boolean(menuItem.checked));
      },
    },
    { type: 'separator' },
    {
      label: 'Stop JARVIS Completely',
      click: () => {
        quitAll('tray:quit');
      },
    },
  ];
  tray.setContextMenu(Menu.buildFromTemplate(template));
}

function setAlwaysOnTopState(flag) {
  const nextFlag = Boolean(flag);
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.setAlwaysOnTop(nextFlag);
  }
  updateTrayMenu();
  sendToRenderer('jarvis:always-on-top-changed', nextFlag);
  return nextFlag;
}

function enterTrayIdle() {
  if (isQuitting || !mainWindow || mainWindow.isDestroyed()) return;
  if (!trayCreated) {
    // Never hide window into limbo if no system tray icon exists
    mainWindow.minimize();
    return;
  }
  isTransitioningToTray = true;
  try {
    setPowerMode('idle');
    if (mainWindow.isVisible()) {
      mainWindow.hide();
    }
  } finally {
    setTimeout(() => {
      isTransitioningToTray = false;
    }, 50);
  }
}

function exitTrayIdle(focus = true) {
  if (isQuitting || !mainWindow || mainWindow.isDestroyed()) return;
  try {
    mainWindow.setSkipTaskbar(false);
  } catch (_) {}
  if (mainWindow.isMinimized()) {
    mainWindow.restore();
  }
  if (!mainWindow.isVisible()) {
    mainWindow.show();
  }
  if (typeof mainWindow.moveTop === 'function') {
    mainWindow.moveTop();
  }
  if (focus) {
    mainWindow.focus();
  }
  setPowerMode('active');
}

function toggleOrWakeWindow() {
  if (isQuitting || !mainWindow || mainWindow.isDestroyed()) return;
  if (!mainWindow.isVisible() || mainWindow.isMinimized() || powerMode === 'idle') {
    exitTrayIdle(true);
  } else if (mainWindow.isFocused()) {
    if (trayCreated) enterTrayIdle();
    else mainWindow.minimize();
  } else {
    exitTrayIdle(true);
  }
}

function resolvePythonExecutable() {
  const pythonwPath = path.join(PROJECT_ROOT, 'venv_stable', 'Scripts', 'pythonw.exe');
  if (fs.existsSync(pythonwPath)) {
    return pythonwPath;
  }
  const pythonPath = path.join(PROJECT_ROOT, 'venv_stable', 'Scripts', 'python.exe');
  if (fs.existsSync(pythonPath)) {
    return pythonPath;
  }
  return 'pythonw.exe';
}

function sendHostEvent(payload) {
  if (!hostWs || typeof globalThis.WebSocket !== 'function') return false;
  if (hostWs.readyState !== globalThis.WebSocket.OPEN) return false;
  try {
    hostWs.send(JSON.stringify(payload));
    return true;
  } catch (_) {
    return false;
  }
}

// ═══════════════════════════════════════════════════════════════════════════════
// PER-DISPLAY CLICK-THROUGH CURSOR OVERLAYS
// ═══════════════════════════════════════════════════════════════════════════════

function createOverlayForDisplay(display) {
  if (isQuitting || !display || !display.bounds) return null;
  const { x, y, width, height } = display.bounds;
  const win = new BrowserWindow({
    x,
    y,
    width,
    height,
    transparent: true,
    frame: false,
    thickFrame: false,
    skipTaskbar: true,
    focusable: false,
    hasShadow: false,
    resizable: false,
    movable: false,
    minimizable: false,
    maximizable: false,
    closable: false,
    show: false,
    enableLargerThanScreen: true,
    backgroundColor: '#00000000',
    webPreferences: {
      preload: OVERLAY_PRELOAD_PATH,
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
      sandbox: false,
    },
  });

  win.setIgnoreMouseEvents(true, { forward: false });
  win.setAlwaysOnTop(true, 'screen-saver');
  try {
    win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  } catch (_) {}
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));

  const entry = { win, display, hideTimer: null };
  overlayWindows.set(display.id, entry);

  win.webContents.on('render-process-gone', (_e, details) => {
    writeLog(`[desktop] overlay render-process-gone display=${display.id} reason=${details?.reason}\n`);
    if (entry.hideTimer) {
      clearTimeout(entry.hideTimer);
      entry.hideTimer = null;
    }
    overlayWindows.delete(display.id);
    if (!win.isDestroyed()) {
      try { win.destroy(); } catch (_) {}
    }
    if (!isQuitting) {
      const currentDisplay = screen.getAllDisplays().find((d) => d.id === display.id);
      if (currentDisplay) {
        createOverlayForDisplay(currentDisplay);
      }
    }
  });

  win.on('closed', () => {
    if (entry.hideTimer) {
      clearTimeout(entry.hideTimer);
      entry.hideTimer = null;
    }
    if (overlayWindows.get(display.id) === entry) {
      overlayWindows.delete(display.id);
    }
  });

  win.loadFile(OVERLAY_HTML_PATH);
  return entry;
}

function syncOverlayDisplays() {
  if (isQuitting) return;
  const displays = screen.getAllDisplays();
  const activeIds = new Set(displays.map((d) => d.id));

  for (const [dispId, entry] of overlayWindows.entries()) {
    if (!activeIds.has(dispId)) {
      if (entry.hideTimer) clearTimeout(entry.hideTimer);
      if (entry.win && !entry.win.isDestroyed()) {
        try { entry.win.destroy(); } catch (_) {}
      }
      overlayWindows.delete(dispId);
    }
  }

  for (const display of displays) {
    const existing = overlayWindows.get(display.id);
    if (!existing || !existing.win || existing.win.isDestroyed()) {
      createOverlayForDisplay(display);
    } else {
      existing.display = display;
      try {
        existing.win.setBounds(display.bounds);
        existing.win.setIgnoreMouseEvents(true, { forward: false });
      } catch (_) {}
    }
  }
}

function hideOverlayEntry(entry) {
  if (!entry) return;
  if (entry.hideTimer) {
    clearTimeout(entry.hideTimer);
    entry.hideTimer = null;
  }
  if (entry.win && !entry.win.isDestroyed()) {
    try {
      entry.win.webContents.send('jarvis:cursor-cmd', { cmd: 'hide' });
    } catch (_) {}
    if (entry.win.isVisible()) {
      try { entry.win.hide(); } catch (_) {}
    }
  }
}

function hideAllOverlays() {
  for (const entry of overlayWindows.values()) {
    hideOverlayEntry(entry);
  }
}

function destroyAllOverlays() {
  for (const entry of overlayWindows.values()) {
    if (entry.hideTimer) {
      clearTimeout(entry.hideTimer);
      entry.hideTimer = null;
    }
    if (entry.win && !entry.win.isDestroyed()) {
      try { entry.win.destroy(); } catch (_) {}
    }
  }
  overlayWindows.clear();
}

function resolveTargetDisplay(cmdObj) {
  if (cmdObj && Number.isFinite(Number(cmdObj.physX)) && Number.isFinite(Number(cmdObj.physY))) {
    const dipPt = screen.screenToDipPoint({
      x: Math.round(Number(cmdObj.physX)),
      y: Math.round(Number(cmdObj.physY)),
    });
    return screen.getDisplayNearestPoint(dipPt);
  }
  if (
    cmdObj &&
    cmdObj.rect &&
    Number.isFinite(Number(cmdObj.rect.left)) &&
    Number.isFinite(Number(cmdObj.rect.top))
  ) {
    const dipPt = screen.screenToDipPoint({
      x: Math.round(Number(cmdObj.rect.left)),
      y: Math.round(Number(cmdObj.rect.top)),
    });
    return screen.getDisplayNearestPoint(dipPt);
  }
  return screen.getPrimaryDisplay();
}

function handleCursorCommand(cmdObj) {
  if (isQuitting || !cmdObj || typeof cmdObj !== 'object') return;
  const cmd = cmdObj.cmd || 'move';
  if (cmd === 'hide' || cmd === 'abort') {
    hideAllOverlays();
    return;
  }

  const targetDisplay = resolveTargetDisplay(cmdObj);
  if (!targetDisplay) return;

  let entry = overlayWindows.get(targetDisplay.id);
  if (!entry || !entry.win || entry.win.isDestroyed()) {
    entry = createOverlayForDisplay(targetDisplay);
  }
  if (!entry || !entry.win || entry.win.isDestroyed()) return;

  // Hide overlays on other monitors so stale indicators do not linger across screens
  for (const [dispId, otherEntry] of overlayWindows.entries()) {
    if (dispId !== targetDisplay.id) {
      hideOverlayEntry(otherEntry);
    }
  }

  const screenToDipFn = (pt) => screen.screenToDipPoint(pt);
  const hasPoint = Number.isFinite(Number(cmdObj.physX)) && Number.isFinite(Number(cmdObj.physY));
  const dipPt = hasPoint
    ? physicalToOverlayDip({ x: cmdObj.physX, y: cmdObj.physY }, targetDisplay, screenToDipFn)
    : null;
  const dipRect = cmdObj.rect
    ? rectToOverlayDip(cmdObj.rect, targetDisplay, screenToDipFn)
    : null;

  if (entry.hideTimer) {
    clearTimeout(entry.hideTimer);
  }
  entry.hideTimer = setTimeout(() => {
    hideOverlayEntry(entry);
  }, OVERLAY_IDLE_HIDE_MS);

  if (!entry.win.isVisible()) {
    entry.win.showInactive();
    entry.win.setIgnoreMouseEvents(true, { forward: false });
    entry.win.setAlwaysOnTop(true, 'screen-saver');
  }

  try {
    entry.win.webContents.send('jarvis:cursor-cmd', {
      cmd,
      dipX: dipPt ? dipPt.x : undefined,
      dipY: dipPt ? dipPt.y : undefined,
      rect: dipRect,
      button: cmdObj.button,
      text: cmdObj.text,
      tone: cmdObj.tone,
      instant: Boolean(cmdObj.instant),
    });
  } catch (_) {}
}

// ═══════════════════════════════════════════════════════════════════════════════
// AUTHENTICATED LOCAL HOST WEBSOCKET & DUAL-MODE IPC BOOTSTRAP
// ═══════════════════════════════════════════════════════════════════════════════

function connectHostWebSocket() {
  if (isQuitting || !ipcConfig || typeof globalThis.WebSocket !== 'function') return;
  if (hostWsReconnectTimer) {
    clearTimeout(hostWsReconnectTimer);
    hostWsReconnectTimer = null;
  }
  if (hostWs && (hostWs.readyState === globalThis.WebSocket.OPEN || hostWs.readyState === globalThis.WebSocket.CONNECTING)) {
    return;
  }

  const hostUrl = `ws://${WS_HOST}:${ipcConfig.port}/?token=${encodeURIComponent(ipcConfig.token)}&role=host`;
  try {
    const ws = new globalThis.WebSocket(hostUrl);
    hostWs = ws;

    ws.addEventListener('open', () => {
      hostWsAttempts = 0;
      writeLog(`[desktop] Host WS connected on ${WS_HOST}:${ipcConfig.port}\n`);
    });

    ws.addEventListener('message', (ev) => {
      try {
        const d = JSON.parse(typeof ev.data === 'string' ? ev.data : String(ev.data));
        if (d.event === 'cursor:cmd') {
          handleCursorCommand(d);
        } else if (d.event === 'minimize_window') {
          if (!isQuitting && mainWindow && !mainWindow.isDestroyed()) mainWindow.minimize();
        } else if (d.event === 'close_window') {
          enterTrayIdle();
        } else if (d.event === 'wake_window') {
          exitTrayIdle(true);
        } else if (d.event === 'quit_app') {
          quitAll('ws:quit_app');
        }
      } catch (_) {}
    });

    const scheduleReconnect = () => {
      if (hostWs === ws) hostWs = null;
      if (isQuitting || backendExited || !ipcConfig) return;
      hostWsAttempts += 1;
      const delay = Math.min(2000, 250 * hostWsAttempts);
      if (!hostWsReconnectTimer) {
        hostWsReconnectTimer = setTimeout(() => {
          hostWsReconnectTimer = null;
          connectHostWebSocket();
        }, delay);
      }
    };

    ws.addEventListener('close', scheduleReconnect);
    ws.addEventListener('error', scheduleReconnect);
  } catch (_) {
    hostWs = null;
  }
}

function spawnHeadlessBackend() {
  if (process.env.JARVIS_MANAGED_BACKEND === '1') {
    const envPort = parseInt(process.env.JARVIS_IPC_PORT || '', 10);
    const envToken = String(process.env.JARVIS_IPC_TOKEN || '').trim();
    writeLog('[desktop] JARVIS_MANAGED_BACKEND=1 detected; reading IPC port/token from env.\n');
    if (Number.isInteger(envPort) && envPort > 0 && envToken) {
      setIpcReady(envPort, envToken);
    } else {
      writeLog('[desktop] Warning: JARVIS_MANAGED_BACKEND=1 missing valid JARVIS_IPC_PORT/JARVIS_IPC_TOKEN.\n');
    }
    return;
  }

  const token = crypto.randomBytes(32).toString('hex');
  const exe = resolvePythonExecutable();
  writeLog(`[desktop] Spawning headless backend: "${exe}" jarvis.py --headless\n`);
  backendExited = false;
  backendProc = spawn(exe, ['jarvis.py', '--headless'], {
    cwd: PROJECT_ROOT,
    windowsHide: true,
    detached: false,
    stdio: ['ignore', 'pipe', 'pipe'],
    env: {
      ...process.env,
      PYTHONUTF8: '1',
      PYTHONIOENCODING: 'utf-8',
      PYTHONUNBUFFERED: '1',
      JARVIS_IPC_TOKEN: token,
      JARVIS_HOST_PID: String(process.pid),
    },
  });

  let stdoutBuffer = '';
  if (backendProc.stdout) {
    backendProc.stdout.on('data', (data) => {
      const text = data.toString('utf8');
      writeLog(text);
      stdoutBuffer += text;
      const lines = stdoutBuffer.split(/\r?\n/);
      stdoutBuffer = lines.pop() || '';
      for (const line of lines) {
        const match = line.match(/JARVIS_IPC_READY\s+(\{.*\})/);
        if (match) {
          try {
            const parsed = JSON.parse(match[1]);
            if (parsed && Number.isInteger(parsed.port) && parsed.port > 0) {
              setIpcReady(parsed.port, token);
            }
          } catch (err) {
            writeLog(`[desktop] Failed to parse JARVIS_IPC_READY: ${err.message}\n`);
          }
        }
      }
    });
  }
  if (backendProc.stderr) {
    backendProc.stderr.on('data', (data) => writeLog(data));
  }
  backendProc.on('error', (err) => {
    backendExited = true;
    writeLog(`[desktop] Backend process error: ${err.message}\n`);
  });
  backendProc.on('exit', (code, signal) => {
    backendExited = true;
    writeLog(`[desktop] Backend process exited (code=${code}, signal=${signal}).\n`);
  });
}

function sendTerminateOverWS(timeoutMs = 400) {
  return new Promise((resolve) => {
    if (typeof globalThis.WebSocket !== 'function') {
      resolve();
      return;
    }

    if (hostWs && hostWs.readyState === globalThis.WebSocket.OPEN) {
      let finished = false;
      const finish = () => {
        if (finished) return;
        finished = true;
        clearTimeout(timer);
        try { hostWs?.close(); } catch (_) {}
        resolve();
      };
      const timer = setTimeout(finish, Math.min(180, timeoutMs));
      try {
        hostWs.addEventListener('close', finish, { once: true });
        hostWs.send(JSON.stringify({ event: 'terminate' }));
      } catch (_) {
        finish();
      }
      return;
    }

    if (!ipcConfig) {
      resolve();
      return;
    }

    let finished = false;
    let ws = null;
    const finish = () => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      if (ws) {
        try {
          if (ws.readyState === globalThis.WebSocket.OPEN || ws.readyState === globalThis.WebSocket.CONNECTING) {
            ws.close();
          }
        } catch (_) {}
      }
      resolve();
    };

    const timer = setTimeout(finish, timeoutMs);
    try {
      const termUrl = `ws://${WS_HOST}:${ipcConfig.port}/?token=${encodeURIComponent(ipcConfig.token)}&role=host`;
      ws = new globalThis.WebSocket(termUrl);
      ws.addEventListener('open', () => {
        try {
          ws.send(JSON.stringify({ event: 'terminate' }));
        } catch (_) {}
        setTimeout(finish, 120);
      });
      ws.addEventListener('close', finish);
      ws.addEventListener('error', finish);
    } catch (_) {
      finish();
    }
  });
}

function runHiddenTaskkill(pid) {
  return new Promise((resolve) => {
    if (!Number.isInteger(pid) || pid <= 0) {
      resolve();
      return;
    }
    execFile(
      'taskkill',
      ['/PID', String(pid), '/T', '/F'],
      { windowsHide: true, timeout: 1500 },
      () => resolve()
    );
  });
}

function isPidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return err && err.code === 'EPERM';
  }
}

async function waitForPidExit(pid, timeoutMs = 600) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (!isPidAlive(pid)) return true;
    await new Promise((r) => setTimeout(r, 60));
  }
  return !isPidAlive(pid);
}

async function quitAll(reason = 'unknown') {
  if (quitPromise) return quitPromise;
  writeLog(`[desktop] quitAll invoked (reason=${reason})\n`);
  quitPromise = (async () => {
    isQuitting = true;
    if (hostWsReconnectTimer) {
      clearTimeout(hostWsReconnectTimer);
      hostWsReconnectTimer = null;
    }

    // 1. Politely request backend termination over authenticated WS (max 400ms)
    await sendTerminateOverWS(400);

    // 2. Immediately dismiss shortcuts, overlays, tray, and main window (quitPromise guards window-all-closed)
    try {
      globalShortcut.unregisterAll();
    } catch (_) {}

    destroyAllOverlays();

    if (tray) {
      try {
        tray.destroy();
      } catch (_) {}
      tray = null;
      trayCreated = false;
    }

    if (mainWindow && !mainWindow.isDestroyed()) {
      try {
        mainWindow.removeAllListeners('close');
        mainWindow.removeAllListeners('minimize');
        mainWindow.destroy();
      } catch (_) {}
      mainWindow = null;
    }

    const isManaged = process.env.JARVIS_MANAGED_BACKEND === '1';
    const managedPid = process.env.JARVIS_BACKEND_PID
      ? parseInt(process.env.JARVIS_BACKEND_PID, 10)
      : null;

    // 3. Give spawned child (or managed jarvis.py parent) up to 1600ms to flush and exit cleanly (code=0)
    if (backendProc && !backendExited) {
      await new Promise((resolve) => {
        const procRef = backendProc;
        const onExit = () => {
          clearTimeout(t);
          resolve();
        };
        const t = setTimeout(() => {
          if (procRef) {
            procRef.removeListener('exit', onExit);
          }
          resolve();
        }, 1600);
        if (procRef) {
          procRef.once('exit', onExit);
        } else {
          clearTimeout(t);
          resolve();
        }
      });
    } else if (isManaged && Number.isInteger(managedPid) && managedPid > 0) {
      await waitForPidExit(managedPid, 1600);
    }

    // 4. Force-kill lingering backend process tree ONLY when we spawned it and graceful wait timed out
    if (!isManaged) {
      const childPid = backendProc && backendProc.pid && !backendExited ? backendProc.pid : null;
      if (childPid) {
        writeLog(`[desktop] Force-killing lingering backend process (pid=${childPid}).\n`);
        await runHiddenTaskkill(childPid);
      }
    }

    closeLogStream();

    app.quit();
    setTimeout(() => app.exit(0), 150).unref();
  })();

  return quitPromise;
}

// ═══════════════════════════════════════════════════════════════════════════════
// MAIN WINDOW, TRAY & IPC HANDLERS
// ═══════════════════════════════════════════════════════════════════════════════

function createWindow() {
  const iconImg = nativeImage.createFromPath(ICON_PATH);

  mainWindow = new BrowserWindow({
    width: 1200,
    height: 860,
    minWidth: 840,
    minHeight: 620,
    show: false,
    center: true,
    title: 'JARVIS — Living Aurora',
    icon: iconImg.isEmpty() ? ICON_PATH : iconImg,
    backgroundColor: '#010103',
    autoHideMenuBar: true,
    webPreferences: {
      preload: PRELOAD_PATH,
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
      sandbox: false,
    },
  });

  mainWindow.setMenuBarVisibility(false);
  mainWindow.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));

  const showWindowSafely = () => {
    if (!isQuitting && mainWindow && !mainWindow.isDestroyed()) {
      if (!mainWindow.isVisible()) {
        mainWindow.show();
      }
      mainWindow.focus();
      setPowerMode('active');
      updateTrayMenu();
    }
  };

  const fallbackShowTimer = setTimeout(() => {
    writeLog('[desktop] Fallback show timer triggered.\n');
    showWindowSafely();
  }, 1200);

  mainWindow.once('ready-to-show', () => {
    clearTimeout(fallbackShowTimer);
    writeLog('[desktop] mainWindow ready-to-show fired.\n');
    showWindowSafely();
  });

  mainWindow.webContents.on('did-fail-load', (_e, code, desc, url) => {
    writeLog(`[desktop] did-fail-load code=${code} desc=${desc} url=${url}\n`);
  });

  mainWindow.webContents.on('render-process-gone', (_e, details) => {
    writeLog(`[desktop] render-process-gone reason=${details?.reason} exitCode=${details?.exitCode}\n`);
  });

  mainWindow.webContents.on('did-finish-load', () => {
    writeLog('[desktop] mainWindow did-finish-load fired.\n');
    if (!isQuitting && mainWindow && !mainWindow.isDestroyed() && !mainWindow.isVisible()) {
      mainWindow.show();
    }
    sendToRenderer('jarvis:power-mode', powerMode);
    if (mainWindow && !mainWindow.isDestroyed()) {
      sendToRenderer('jarvis:always-on-top-changed', mainWindow.isAlwaysOnTop());
    }
    if (ipcConfig) {
      sendToRenderer('jarvis:ipc-ready', ipcConfig);
    }
  });

  // X close button = completely stop JARVIS
  mainWindow.on('close', (e) => {
    writeLog(`[desktop] mainWindow close event (isQuitting=${isQuitting})\n`);
    if (!isQuitting) {
      e.preventDefault();
      quitAll('window:close');
    }
  });

  mainWindow.on('closed', () => {
    writeLog('[desktop] mainWindow closed event fired.\n');
    mainWindow = null;
  });

  mainWindow.on('minimize', () => {
    writeLog(`[desktop] mainWindow minimize event (isQuitting=${isQuitting})\n`);
  });

  mainWindow.on('show', () => {
    if (!isQuitting && !isTransitioningToTray && powerMode === 'idle') {
      setPowerMode('active');
    }
  });

  mainWindow.on('restore', () => {
    if (!isQuitting && !isTransitioningToTray) {
      setPowerMode('active');
    }
  });

  mainWindow.loadFile(UI_INDEX_PATH);
}

function createTray() {
  try {
    const iconFile = fs.existsSync(TRAY_ICON_PATH) ? TRAY_ICON_PATH : ICON_PATH;
    const trayIcon = nativeImage.createFromPath(iconFile);
    tray = new Tray(trayIcon.isEmpty() ? iconFile : trayIcon);
    trayCreated = true;
    tray.setToolTip('JARVIS AI Companion');
    updateTrayMenu();
    tray.on('click', () => exitTrayIdle(true));
    tray.on('double-click', () => exitTrayIdle(true));
  } catch (err) {
    tray = null;
    trayCreated = false;
    writeLog(`[desktop] Warning: Tray creation failed: ${err.message}\n`);
  }
}

function registerIPC() {
  ipcMain.handle('jarvis:get-ipc-config', () => ipcConfig);

  ipcMain.on('jarvis:window-control', (_event, action) => {
    if (action === 'minimize' && !isQuitting && mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.minimize();
    } else if (action === 'hide') {
      enterTrayIdle();
    } else if (action === 'show') {
      exitTrayIdle(true);
    } else if (action === 'quit') {
      quitAll('ipc:window-control');
    }
  });

  ipcMain.on('jarvis:minimize-window', () => {
    if (!isQuitting && mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.minimize();
    }
  });
  ipcMain.on('jarvis:minimize-to-tray', () => enterTrayIdle());
  ipcMain.on('jarvis:hide-window', () => enterTrayIdle());
  ipcMain.on('jarvis:show-window', () => exitTrayIdle(true));
  ipcMain.on('jarvis:quit-app', () => {
    quitAll('ipc:jarvis:quit-app');
  });
  ipcMain.on('jarvis:power-mode-sync', (_event, mode) => {
    if (mode === 'active' || mode === 'idle') {
      powerMode = mode;
    }
  });

  ipcMain.handle('jarvis:set-always-on-top', (_event, flag) => {
    return setAlwaysOnTopState(flag);
  });

  ipcMain.handle('jarvis:get-window-state', () => {
    const alive = Boolean(mainWindow && !mainWindow.isDestroyed());
    return {
      visible: alive ? mainWindow.isVisible() : false,
      minimized: alive ? mainWindow.isMinimized() : false,
      focused: alive ? mainWindow.isFocused() : false,
      alwaysOnTop: alive ? mainWindow.isAlwaysOnTop() : false,
      powerMode,
      trayCreated,
    };
  });

  ipcMain.on('jarvis:reminder-due', (_event, reminder) => {
    const bodyText =
      reminder && reminder.reminder_text
        ? String(reminder.reminder_text)
        : 'You have a due reminder.';
    if (Notification.isSupported()) {
      try {
        const iconImg = nativeImage.createFromPath(ICON_PATH);
        const notif = new Notification({
          title: 'JARVIS Reminder',
          body: bodyText,
          icon: iconImg.isEmpty() ? ICON_PATH : iconImg,
        });
        notif.on('click', () => exitTrayIdle(true));
        notif.show();
      } catch (_) {}
    }
    exitTrayIdle(true);
  });
}

function registerGlobalShortcuts() {
  try {
    const wakeReg = globalShortcut.register('Alt+J', toggleOrWakeWindow);
    if (!wakeReg) {
      writeLog('[desktop] Warning: globalShortcut Alt+J registration returned false.\n');
    }
  } catch (err) {
    writeLog(`[desktop] Warning: globalShortcut Alt+J error: ${err.message}\n`);
  }

  try {
    const abortReg = globalShortcut.register('Alt+Escape', () => {
      writeLog('[desktop] Alt+Escape panic abort triggered.\n');
      hideAllOverlays();
      sendHostEvent({ event: 'panic_abort', reason: 'hotkey' });
    });
    if (!abortReg) {
      writeLog('[desktop] Warning: globalShortcut Alt+Escape registration returned false.\n');
    }
  } catch (err) {
    writeLog(`[desktop] Warning: globalShortcut Alt+Escape error: ${err.message}\n`);
  }
}

app.on('second-instance', () => {
  exitTrayIdle(true);
});

if (gotSingleInstanceLock) {
  app.whenReady().then(() => {
    initLogStream();
    registerIPC();
    spawnHeadlessBackend();
    if (isQuitting) return;
    createWindow();
    createTray();
    syncOverlayDisplays();
    screen.on('display-added', syncOverlayDisplays);
    screen.on('display-removed', syncOverlayDisplays);
    screen.on('display-metrics-changed', syncOverlayDisplays);
    registerGlobalShortcuts();
  });
}

app.on('child-process-gone', (_event, details) => {
  writeLog(`[desktop] child-process-gone type=${details?.type} reason=${details?.reason} exitCode=${details?.exitCode}\n`);
});

app.on('window-all-closed', () => {
  writeLog(`[desktop] window-all-closed (isQuitting=${isQuitting})\n`);
  if (!isQuitting) {
    quitAll('app:window-all-closed');
  } else if (!quitPromise) {
    app.quit();
  }
});

app.on('before-quit', (e) => {
  writeLog(`[desktop] before-quit (isQuitting=${isQuitting})\n`);
  if (!isQuitting) {
    e.preventDefault();
    quitAll('app:before-quit');
  }
});

app.on('will-quit', () => {
  writeLog('[desktop] will-quit fired.\n');
  try {
    globalShortcut.unregisterAll();
  } catch (_) {}
  closeLogStream();
});
