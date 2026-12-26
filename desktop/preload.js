const { contextBridge, ipcRenderer } = require('electron');

function subscribe(channel, callback) {
  if (typeof callback !== 'function') {
    return () => {};
  }
  const listener = (_event, payload) => {
    try {
      callback(payload);
    } catch (err) {
      console.error(`[preload] listener error on ${channel}:`, err);
    }
  };
  ipcRenderer.on(channel, listener);
  return () => {
    ipcRenderer.removeListener(channel, listener);
  };
}

contextBridge.exposeInMainWorld('jarvisDesktop', {
  isElectron: true,
  getIpcConfig: () => ipcRenderer.invoke('jarvis:get-ipc-config'),
  onIpcReady: (callback) => subscribe('jarvis:ipc-ready', callback),
  windowControl: (action) => ipcRenderer.send('jarvis:window-control', action),
  minimizeWindow: () => ipcRenderer.send('jarvis:minimize-window'),
  minimizeToTray: () => ipcRenderer.send('jarvis:minimize-to-tray'),
  hideWindow: () => ipcRenderer.send('jarvis:hide-window'),
  showWindow: () => ipcRenderer.send('jarvis:show-window'),
  quitApp: () => ipcRenderer.send('jarvis:quit-app'),
  setAlwaysOnTop: (flag) => ipcRenderer.invoke('jarvis:set-always-on-top', !!flag),
  getWindowState: () => ipcRenderer.invoke('jarvis:get-window-state'),
  notifyReminderDue: (reminder) => ipcRenderer.send('jarvis:reminder-due', reminder),
  syncPowerMode: (mode) => ipcRenderer.send('jarvis:power-mode-sync', mode),
  onPowerModeChange: (callback) => subscribe('jarvis:power-mode', callback),
  onAlwaysOnTopChange: (callback) => subscribe('jarvis:always-on-top-changed', callback),
});
