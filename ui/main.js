// ═══════════════════════════════════════════════════════════
// JARVIS — LEAN LIVING AURORA ENGINE
// Lightweight 2-octave GPU Aurora orb + authenticated local IPC
// ═══════════════════════════════════════════════════════════

const canvas = document.getElementById('fluid-canvas');
const gl = canvas ? (canvas.getContext('webgl') || canvas.getContext('experimental-webgl')) : null;

function resize() {
    if (!canvas) return;
    // Clamp DPR <= 1.0 for ARM64 / SwiftShader GPU efficiency
    const dpr = Math.min(window.devicePixelRatio || 1, 1.0);
    canvas.width = Math.max(1, Math.floor(window.innerWidth * dpr));
    canvas.height = Math.max(1, Math.floor(window.innerHeight * dpr));
    canvas.style.width = window.innerWidth + 'px';
    canvas.style.height = window.innerHeight + 'px';
    if (gl) gl.viewport(0, 0, canvas.width, canvas.height);
}
resize();
if (typeof window.addEventListener === 'function') {
    window.addEventListener('resize', resize);
}

const vertSrc = `attribute vec2 a_position; void main() { gl_Position = vec4(a_position, 0.0, 1.0); }`;

// Lightweight 2-octave GPU Aurora orb shader (replaces 42-sample/pixel FBM)
const fragSrc = `
precision mediump float;
uniform float u_time;
uniform vec2 u_resolution;
uniform vec3 u_color1;
uniform vec3 u_color2;
uniform vec3 u_color3;
uniform float u_intensity;
uniform float u_speed;
uniform float u_pulse;
uniform float u_audio_level;

float hash21(vec2 p) {
    p = fract(p * vec2(123.34, 456.21));
    p += dot(p, p + 45.32);
    return fract(p.x * p.y);
}

float vnoise(vec2 p) {
    vec2 i = floor(p);
    vec2 f = fract(p);
    vec2 u = f * f * (3.0 - 2.0 * f);
    float a = hash21(i);
    float b = hash21(i + vec2(1.0, 0.0));
    float c = hash21(i + vec2(0.0, 1.0));
    float d = hash21(i + vec2(1.0, 1.0));
    return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);
}

float fbm2(vec2 p) {
    float v = 0.0;
    float a = 0.55;
    for (int i = 0; i < 2; i++) {
        v += a * vnoise(p);
        p = p * 2.05 + vec2(1.7, 2.3);
        a *= 0.45;
    }
    return v;
}

void main() {
    vec2 p = (gl_FragCoord.xy - 0.5 * u_resolution) / min(u_resolution.x, u_resolution.y);
    float t = u_time * (u_speed + u_audio_level * 0.22);
    float dist = length(p);
    float angle = atan(p.y, p.x);

    float wave = sin(angle * 4.0 + t * 2.5) * u_audio_level * 0.08;
    vec2 q = p + vec2(cos(angle), sin(angle)) * wave;

    float n1 = fbm2(q * 2.2 + vec2(t * 0.18, -t * 0.14));
    float n2 = fbm2(q * 3.1 + vec2(-t * 0.12, t * 0.20) + 3.0);

    float orb = exp(-dist * (2.6 - u_audio_level * 0.35));
    vec3 col = mix(u_color1, u_color2, smoothstep(0.2, 0.85, n1)) * orb * 1.15;
    col += u_color3 * smoothstep(0.35, 0.9, n2) * orb * 0.65;

    float rippleRadius = 0.28 + u_audio_level * 0.18;
    float ripple = exp(-pow(dist - rippleRadius, 2.0) * 65.0) * (u_audio_level * 1.3 + 0.08);
    col += mix(u_color1, u_color2, 0.5 + 0.5 * sin(angle * 2.0 + t)) * ripple * 0.7;

    float pulse = 0.5 + 0.5 * sin(t * 2.0 + dist * 4.0);
    col += col * pulse * (u_pulse + u_audio_level * 0.3) * 0.25;
    col *= (u_intensity + u_audio_level * 0.18);

    float vig = smoothstep(1.25, 0.15, dist);
    col *= vig;
    col = clamp(col, 0.0, 1.0);
    gl_FragColor = vec4(col, 1.0);
}`;

function createShader(type, src) {
    const s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
        console.error(gl.getShaderInfoLog(s));
        return null;
    }
    return s;
}

let program, uTime, uRes, uC1, uC2, uC3, uInt, uSpd, uPls, uAudioLevel;
if (gl) {
    program = gl.createProgram();
    gl.attachShader(program, createShader(gl.VERTEX_SHADER, vertSrc));
    gl.attachShader(program, createShader(gl.FRAGMENT_SHADER, fragSrc));
    gl.linkProgram(program);
    gl.useProgram(program);
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    const pos = gl.getAttribLocation(program, 'a_position');
    gl.enableVertexAttribArray(pos);
    gl.vertexAttribPointer(pos, 2, gl.FLOAT, false, 0, 0);
    uTime = gl.getUniformLocation(program, 'u_time');
    uRes = gl.getUniformLocation(program, 'u_resolution');
    uC1 = gl.getUniformLocation(program, 'u_color1');
    uC2 = gl.getUniformLocation(program, 'u_color2');
    uC3 = gl.getUniformLocation(program, 'u_color3');
    uInt = gl.getUniformLocation(program, 'u_intensity');
    uSpd = gl.getUniformLocation(program, 'u_speed');
    uPls = gl.getUniformLocation(program, 'u_pulse');
    uAudioLevel = gl.getUniformLocation(program, 'u_audio_level');
}

// ═══ GPU-COMPOSITED RADIAL AUDIO EQUALIZER BARS (scaleY ONLY) ═══
const waveBarsContainer = document.getElementById('audio-wave-bars');
const waveBarItems = []; // { el, baseTransform }
if (waveBarsContainer) {
    waveBarsContainer.innerHTML = '';
    const totalBars = 20;
    const radius = 135;
    for (let i = 0; i < totalBars; i++) {
        const angle = (i / totalBars) * Math.PI * 2;
        const bar = document.createElement('div');
        bar.className = 'wave-bar-item';
        const x = Math.round(Math.cos(angle) * radius * 10) / 10;
        const y = Math.round(Math.sin(angle) * radius * 10) / 10;
        const deg = Math.round(((angle * 180 / Math.PI) + 90) * 10) / 10;
        const baseTransform = `translate3d(${x}px, ${y}px, 0) rotate(${deg}deg)`;
        bar.style.transform = `${baseTransform} scaleY(1)`;
        waveBarsContainer.appendChild(bar);
        waveBarItems.push({ el: bar, baseTransform });
    }
}

// ═══ VIBRANT PALETTES ═══
const palettes = {
    idle:      { c1: [0.00, 0.45, 1.00], c2: [0.55, 0.10, 0.95], c3: [0.00, 0.85, 0.95], int: 1.10, spd: 0.16, pls: 0.0 },
    listening: { c1: [1.00, 0.05, 0.45], c2: [1.00, 0.25, 0.00], c3: [0.90, 0.00, 0.70], int: 1.38, spd: 0.30, pls: 0.0 },
    thinking:  { c1: [0.75, 0.10, 1.00], c2: [0.10, 0.40, 1.00], c3: [1.00, 0.00, 0.75], int: 1.25, spd: 0.24, pls: 0.0 },
    speaking:  { c1: [1.00, 0.60, 0.00], c2: [1.00, 0.15, 0.15], c3: [0.90, 0.20, 0.90], int: 1.30, spd: 0.22, pls: 0.7 },
};

let cur = { c1: [...palettes.idle.c1], c2: [...palettes.idle.c2], c3: [...palettes.idle.c3], int: 1.10, spd: 0.16, pls: 0.0 };
let tgt = { ...cur, c1: [...cur.c1], c2: [...cur.c2], c3: [...cur.c3] };

let targetAudioLevel = 0.0;
let curAudioLevel = 0.0;

function lv(a, b, t) { return a + (b - a) * t; }
function la(a, b, t) { return a.map((v, i) => lv(v, b[i], t)); }

const startT = performance.now();
let isPowerIdle = false;
let isWindowHidden = false;
let rafId = null;

function shouldRender() {
    return !isPowerIdle && !isWindowHidden && !document.hidden;
}

function startRenderLoop() {
    if (rafId === null && shouldRender()) {
        rafId = requestAnimationFrame(render);
    }
}

function stopRenderLoop() {
    if (rafId !== null && typeof cancelAnimationFrame === 'function') {
        cancelAnimationFrame(rafId);
    }
    rafId = null;
}

function render() {
    if (!shouldRender()) {
        rafId = null;
        return;
    }
    rafId = requestAnimationFrame(render);

    curAudioLevel = curAudioLevel * 0.78 + targetAudioLevel * 0.22;
    targetAudioLevel *= 0.88;

    const t = 0.045;
    cur.c1 = la(cur.c1, tgt.c1, t);
    cur.c2 = la(cur.c2, tgt.c2, t);
    cur.c3 = la(cur.c3, tgt.c3, t);
    cur.int = lv(cur.int, tgt.int, t);
    cur.spd = lv(cur.spd, tgt.spd, t);
    cur.pls = lv(cur.pls, tgt.pls, t);

    if (gl && program) {
        gl.uniform1f(uTime, (performance.now() - startT) / 1000);
        gl.uniform2f(uRes, canvas.width, canvas.height);
        gl.uniform3fv(uC1, cur.c1);
        gl.uniform3fv(uC2, cur.c2);
        gl.uniform3fv(uC3, cur.c3);
        gl.uniform1f(uInt, cur.int);
        gl.uniform1f(uSpd, cur.spd);
        gl.uniform1f(uPls, cur.pls);
        if (uAudioLevel) gl.uniform1f(uAudioLevel, curAudioLevel);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    }

    const ringBox = document.getElementById('breath-rings');
    if (ringBox) {
        const clampedLevel = Math.min(1.0, Math.max(0.0, curAudioLevel));
        const scale = 1.0 + clampedLevel * 0.14;
        ringBox.style.transform = `scale(${scale.toFixed(3)})`;
    }

    const nowMs = performance.now();
    for (let i = 0; i < waveBarItems.length; i++) {
        const item = waveBarItems[i];
        const barPhase = Math.sin(nowMs * 0.006 + i * 0.45);
        const activeLevel = (currentState === 'listening' || currentState === 'speaking') ? curAudioLevel : (curAudioLevel * 0.2);
        const scaleY = 0.7 + Math.min(2.4, (activeLevel * 2.6 * (0.65 + 0.35 * barPhase)));
        item.el.style.transform = `${item.baseTransform} scaleY(${scaleY.toFixed(3)})`;
        item.el.style.opacity = (0.25 + activeLevel * 0.75).toFixed(2);
    }
}

if (typeof document.addEventListener === 'function') {
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) stopRenderLoop();
        else startRenderLoop();
    });
}
startRenderLoop();

// ═══════════════════════════════════════
// STATE ENGINE
// ═══════════════════════════════════════
let currentState = 'idle';

function changeState(newState) {
    if (!newState) return;
    currentState = newState;
    const p = palettes[newState] || palettes.idle;
    tgt = { c1: [...p.c1], c2: [...p.c2], c3: [...p.c3], int: p.int, spd: p.spd, pls: p.pls };

    Array.from(document.body.classList).forEach(c => {
        if (c.startsWith('state-')) document.body.classList.remove(c);
    });
    document.body.classList.add(`state-${newState}`);

    const el = document.getElementById('status-text');
    const sysEl = document.getElementById('system-status');
    const coinEl = document.getElementById('jarvis-coin');
    if (coinEl) coinEl.className = `coin-fab state-${newState}`;

    const inputW = document.getElementById('chat-input-wrapper');
    const micI = document.getElementById('mic-status-indicator');
    if (inputW) inputW.classList.remove('listening-active');
    if (micI) micI.className = 'mic-breath';

    if (isPowerIdle) {
        if (el) el.innerText = 'PAUSED';
        if (sysEl) sysEl.innerText = 'PAUSED';
        if (micI) micI.classList.add('idle');
        return;
    }

    switch (newState) {
        case 'idle':
            if (el) el.innerText = 'GEMINI LIVE';
            if (sysEl) sysEl.innerText = 'LIVE';
            if (micI) micI.classList.add('idle');
            break;
        case 'listening':
            if (el) el.innerText = 'LISTENING';
            if (sysEl) sysEl.innerText = 'REC';
            if (inputW) inputW.classList.add('listening-active');
            if (micI) micI.classList.add('listening');
            break;
        case 'thinking':
            if (el) el.innerText = 'THINKING';
            if (sysEl) sysEl.innerText = 'AI';
            break;
        case 'speaking':
            if (el) el.innerText = 'SPEAKING';
            if (sysEl) sysEl.innerText = 'OUT';
            if (micI) micI.classList.add('speaking');
            break;
    }
}

// ═══════════════════════════════════════
// SCREEN MODE, PANIC ABORT & TIER-2 CONFIRM
// ═══════════════════════════════════════
let currentScreenMode = 'auto';
let pendingActionId = null;

function setScreenModeUI(mode) {
    const safeMode = (mode === 'on_demand' || mode === 'off') ? mode : 'auto';
    currentScreenMode = safeMode;
    document.querySelectorAll('#screen-mode-group [data-screen-mode]').forEach((btn) => {
        btn.classList.toggle('active', btn.getAttribute('data-screen-mode') === safeMode);
    });
}

function updateScreenStatusUI(data) {
    if (!data || typeof data !== 'object') return;
    if (data.mode) setScreenModeUI(data.mode);
    const pill = document.getElementById('screen-status-pill');
    if (!pill) return;

    const st = data.state || 'idle_skip';
    const mode = data.mode || currentScreenMode;
    pill.classList.remove('tone-auto', 'tone-streaming', 'tone-paused', 'tone-off');

    if (mode === 'off' || st === 'off') {
        pill.textContent = 'Screen: Off';
        pill.classList.add('tone-off');
    } else if (st === 'paused_privacy') {
        pill.textContent = data.detail ? `Paused (${data.detail})` : 'Screen: Privacy Paused';
        pill.classList.add('tone-paused');
    } else if (st === 'streaming') {
        pill.textContent = mode === 'on_demand' ? 'Screen: On-Demand' : 'Screen: Streaming';
        pill.classList.add('tone-streaming');
    } else {
        pill.textContent = mode === 'on_demand' ? 'Screen: On-Demand' : 'Screen: Auto';
        pill.classList.add('tone-auto');
    }
}

function showConfirmationBanner(data) {
    const banner = document.getElementById('confirm-banner');
    const summaryEl = document.getElementById('confirm-summary');
    if (!banner || !data || !data.action_id) return;
    pendingActionId = String(data.action_id);
    if (summaryEl) {
        const reason = data.reason ? ` (${data.reason})` : '';
        summaryEl.textContent = `${data.summary || 'High-risk action'}${reason}`;
    }
    banner.hidden = false;
    banner.classList.add('visible');
}

function hideConfirmationBanner() {
    const banner = document.getElementById('confirm-banner');
    pendingActionId = null;
    if (banner) {
        banner.hidden = true;
        banner.classList.remove('visible');
    }
}

function resolveConfirmation(approved) {
    const actionId = pendingActionId;
    hideConfirmationBanner();
    if (!actionId) return;
    sendWS({ event: 'confirm_action', action_id: actionId, approved: Boolean(approved) });
}

function triggerPanicAbort() {
    hideConfirmationBanner();
    sendWS({ event: 'panic_abort', reason: 'ui_button' });
    appendTranscript('[SYSTEM]: Panic abort triggered.');
}

// ═══════════════════════════════════════
// AUTHENTICATED WEBSOCKET & NATIVE DESKTOP IPC
// ═══════════════════════════════════════
let ws = null;
let wsUrl = null;
let wsConnectedOnce = false;
let wsReconnectTimer = null;
let heartbeatTimer = null;
let isAlwaysOnTop = false;
let isShuttingDown = false;
let ipcReadySubscribed = false;

function startHeartbeat() {
    if (heartbeatTimer || !ws || ws.readyState !== WebSocket.OPEN || isPowerIdle) return;
    heartbeatTimer = setInterval(() => {
        if (!isPowerIdle && ws && ws.readyState === WebSocket.OPEN) {
            sendWS({ event: 'heartbeat' });
        }
    }, 1000);
}

function stopHeartbeat() {
    if (heartbeatTimer) {
        clearInterval(heartbeatTimer);
        heartbeatTimer = null;
    }
}

function requestInitialDashboardData() {
    sendWS({ event: 'sync_pipeline' });
    sendWS({ event: 'get_notes', query: '' });
    sendWS({ event: 'get_reminders' });
    sendWS({ event: 'get_tasks' });
    sendWS({ event: 'get_profiles' });
}

function updatePowerToggleButton(idle) {
    const btn = document.getElementById('power-toggle-btn');
    if (!btn) return;
    btn.classList.toggle('active', !idle);
    btn.classList.toggle('paused', !!idle);
    btn.setAttribute('aria-pressed', idle ? 'false' : 'true');
    btn.title = idle ? 'Start JARVIS' : 'Pause JARVIS (Standby)';
    if (typeof btn.querySelector === 'function') {
        const lbl = btn.querySelector('.power-label');
        if (lbl) lbl.textContent = idle ? 'Start JARVIS' : 'Pause';
    }
}

function togglePowerState() {
    setPowerMode(isPowerIdle ? 'active' : 'idle');
}

function setPowerMode(mode, options = {}) {
    const emitWS = options.emitWS !== false;
    const syncDesktop = options.syncDesktop !== false;
    if (mode === 'idle') {
        const wasIdle = isPowerIdle;
        isPowerIdle = true;
        stopRenderLoop();
        stopHeartbeat();
        clearCaptionTimers();
        document.body.classList.add('power-idle');
        updatePowerToggleButton(true);
        const stEl = document.getElementById('status-text');
        const sysEl = document.getElementById('system-status');
        if (stEl) stEl.innerText = 'PAUSED';
        if (sysEl) sysEl.innerText = 'PAUSED';
        if (!wasIdle && emitWS) {
            sendWS({ event: 'enter_idle' });
        }
        if (syncDesktop) {
            window.jarvisDesktop?.syncPowerMode?.('idle');
        }
    } else if (mode === 'active') {
        const wasIdle = isPowerIdle;
        isPowerIdle = false;
        document.body.classList.remove('power-idle');
        updatePowerToggleButton(false);
        changeState(currentState || 'idle');
        startRenderLoop();
        startHeartbeat();
        if (wasIdle && emitWS) {
            sendWS({ event: 'wake_up' });
            requestInitialDashboardData();
        } else if (!wasIdle && emitWS) {
            sendWS({ event: 'heartbeat' });
        }
        if (syncDesktop) {
            window.jarvisDesktop?.syncPowerMode?.('active');
        }
    }
}

function updatePinButton(flag) {
    isAlwaysOnTop = !!flag;
    const pinBtn = document.getElementById('pin-btn');
    if (pinBtn) {
        pinBtn.classList.toggle('active', isAlwaysOnTop);
        pinBtn.setAttribute('aria-pressed', isAlwaysOnTop ? 'true' : 'false');
        pinBtn.title = isAlwaysOnTop ? 'Always on Top (Pinned)' : 'Always on Top';
    }
}

async function toggleAlwaysOnTop() {
    const next = !isAlwaysOnTop;
    if (window.jarvisDesktop?.setAlwaysOnTop) {
        try {
            const applied = await window.jarvisDesktop.setAlwaysOnTop(next);
            updatePinButton(typeof applied === 'boolean' ? applied : next);
        } catch (e) {
            console.error('setAlwaysOnTop error:', e);
        }
    } else {
        updatePinButton(next);
    }
}

window.jarvisDesktop?.onPowerModeChange?.((mode) => {
    setPowerMode(mode, { emitWS: true, syncDesktop: false });
});

window.jarvisDesktop?.onAlwaysOnTopChange?.((flag) => {
    updatePinButton(flag);
});

if (window.jarvisDesktop?.getWindowState) {
    window.jarvisDesktop.getWindowState().then((st) => {
        if (!st) return;
        if (typeof st.alwaysOnTop === 'boolean') updatePinButton(st.alwaysOnTop);
        if (st.powerMode === 'idle' || st.powerMode === 'active') setPowerMode(st.powerMode);
    }).catch(() => {});
}

function openWebSocketWithUrl(targetUrl) {
    if (!targetUrl || isShuttingDown) return;
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) && wsUrl === targetUrl) {
        return;
    }
    if (wsReconnectTimer) {
        clearTimeout(wsReconnectTimer);
        wsReconnectTimer = null;
    }
    wsUrl = targetUrl;
    try {
        ws = new WebSocket(targetUrl);
        window.ws = ws;
    } catch (_) {
        return;
    }

    ws.onopen = () => {
        wsConnectedOnce = true;
        changeState('idle');
        if (isPowerIdle) {
            sendWS({ event: 'enter_idle' });
        } else {
            startHeartbeat();
            requestInitialDashboardData();
        }
    };

    ws.onmessage = (ev) => {
        try {
            const d = JSON.parse(ev.data);
            if (d.audio_level !== undefined) {
                targetAudioLevel = d.audio_level;
            }
            if (d.state) {
                changeState(d.state);
            }
            if (d.caption) { updateCaptions(d.caption); }
            if (d.transcript) {
                appendTranscript(d.transcript);
                if (!String(d.transcript).startsWith('[SYSTEM]:')) {
                    updateCaptions(d.transcript);
                }
            }
            if (d.event === 'screen_status') {
                updateScreenStatusUI(d);
            } else if (d.event === 'confirmation_required') {
                showConfirmationBanner(d);
            } else if (d.event === 'memory_data') {
                window.handleMemoryData?.(d);
            } else if (d.event === 'minimize_window') {
                minimizeInterface();
            } else if (d.event === 'close_window') {
                if (window.jarvisDesktop?.minimizeToTray) window.jarvisDesktop.minimizeToTray();
                else window.close();
            } else if (d.event === 'quit_app') {
                if (window.jarvisDesktop?.quitApp) window.jarvisDesktop.quitApp();
                else window.close();
            } else if (d.event === 'wake_window') {
                window.jarvisDesktop?.showWindow?.();
                maximizeInterface();
            } else if (d.event === 'reminder_due') {
                window.jarvisDesktop?.notifyReminderDue?.(d.reminder);
                window.handleReminderDue?.(d.reminder);
                sendWS({ event: 'get_reminders' });
            } else if (d.event === 'notes_data') {
                window.handleNotesData?.(d);
            } else if (d.event === 'reminders_data') {
                window.handleRemindersData?.(d);
            } else if (d.event === 'tasks_data') {
                window.handleTasksData?.(d);
            } else if (d.event === 'profiles_data') {
                window.handleProfilesData?.(d);
            } else if (d.event === 'profile_changed') {
                window.handleProfileChanged?.(d);
            } else if (d.event === 'idle_acknowledged') {
                setPowerMode(d.idle ? 'idle' : 'active', { emitWS: false, syncDesktop: true });
            }
        } catch (e) {
            console.error('WS error:', e);
        }
    };

    ws.onclose = () => {
        stopHeartbeat();
        window.ws = null;
        const el = document.getElementById('status-text');
        if (isShuttingDown) {
            if (el) el.innerText = 'STOPPING...';
            return;
        }
        if (el) el.innerText = isPowerIdle ? 'PAUSED' : 'SYSTEM OFFLINE';
        if (wsUrl) {
            wsReconnectTimer = setTimeout(() => {
                wsReconnectTimer = null;
                openWebSocketWithUrl(wsUrl);
            }, wsConnectedOnce ? 1500 : 350);
        }
    };
}

async function connectWebSocket(explicitUrl) {
    if (explicitUrl) {
        openWebSocketWithUrl(explicitUrl);
        return;
    }

    if (!ipcReadySubscribed && window.jarvisDesktop?.onIpcReady) {
        ipcReadySubscribed = true;
        window.jarvisDesktop.onIpcReady((cfg) => {
            if (cfg && cfg.url) {
                openWebSocketWithUrl(cfg.url);
            }
        });
    }

    if (window.jarvisDesktop?.getIpcConfig) {
        try {
            const cfg = await window.jarvisDesktop.getIpcConfig();
            if (cfg && cfg.url) {
                openWebSocketWithUrl(cfg.url);
                return;
            }
        } catch (_) {}
    }

    if (window.JARVIS_WS_URL) {
        openWebSocketWithUrl(window.JARVIS_WS_URL);
    }
}

function sendWS(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify(obj));
    }
}
window.sendWS = sendWS;

// ═══════════════════════════════════════
// MINIMIZE / SHUTDOWN
// ═══════════════════════════════════════
function minimizeInterface() {
    isWindowHidden = true;
    stopRenderLoop();
    if (window.jarvisDesktop?.minimizeWindow) {
        window.jarvisDesktop.minimizeWindow();
    } else if (window.jarvisDesktop?.minimizeToTray) {
        window.jarvisDesktop.minimizeToTray();
    } else {
        document.body.classList.add('minimized-layout');
    }
}

function maximizeInterface() {
    isWindowHidden = false;
    document.body.classList.remove('minimized-layout');
    if (isPowerIdle) {
        setPowerMode('active');
    } else {
        startRenderLoop();
        sendWS({ event: 'heartbeat' });
    }
}

function shutdownJarvis() {
    isShuttingDown = true;
    stopHeartbeat();
    const btn = document.getElementById('shutdown-btn');
    if (btn) {
        btn.disabled = true;
        if (typeof btn.querySelector === 'function') {
            const lbl = btn.querySelector('.shutdown-label');
            if (lbl) lbl.textContent = 'Stopping...';
        }
    }
    sendWS({ event: 'terminate' });
    if (window.jarvisDesktop?.quitApp) {
        window.jarvisDesktop.quitApp();
    } else {
        setTimeout(() => window.close(), 150);
    }
}

window.minimizeInterface = minimizeInterface;
window.maximizeInterface = maximizeInterface;
window.shutdownJarvis = shutdownJarvis;
window.toggleAlwaysOnTop = toggleAlwaysOnTop;
window.setPowerMode = setPowerMode;
window.togglePowerState = togglePowerState;
window.getIsPowerIdle = () => isPowerIdle;
window.triggerPanicAbort = triggerPanicAbort;
window.resolveConfirmation = resolveConfirmation;
window.setScreenModeUI = setScreenModeUI;

// ═══════════════════════════════════════
// CHAT & INPUT
// ═══════════════════════════════════════
const chatInput = document.getElementById('user-text-input');
const sendBtn = document.getElementById('send-btn');

function sendText() {
    if (!chatInput) return;
    const t = chatInput.value.trim();
    if (!t) return;
    if (isPowerIdle) {
        setPowerMode('active');
    }
    appendTranscript(`[USER]: ${t}`);
    sendWS({ event: 'chat_input', text: t });
    chatInput.value = '';
    chatInput.style.height = 'auto';
}
if (chatInput) {
    chatInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            sendText();
        }
    });
    chatInput.addEventListener('input', function () {
        this.style.height = 'auto';
        this.style.height = (this.scrollHeight - 4) + 'px';
    });
}
if (sendBtn) sendBtn.addEventListener('click', sendText);

// ═══════════════════════════════════════
// TRANSCRIPT & CAPTIONS (TRACKED TIMERS)
// ═══════════════════════════════════════
function appendTranscript(text) {
    const log = document.getElementById('chat-log');
    if (!log) return;
    const m = document.createElement('div');
    m.className = 'chat-message';
    if (text.startsWith('[USER]:')) { m.classList.add('user-msg'); m.innerText = text.replace('[USER]:', '').trim(); }
    else if (text.startsWith('[JARVIS]:')) { m.classList.add('jarvis-msg'); m.innerText = text.replace('[JARVIS]:', '').trim(); }
    else if (text.startsWith('[SYSTEM]:')) { m.classList.add('system-msg'); m.innerText = text.replace('[SYSTEM]:', '').trim(); }
    else { m.classList.add('system-msg'); m.innerText = text; }
    log.appendChild(m);
    log.scrollTop = log.scrollHeight;
    while (log.children.length > 20) log.removeChild(log.firstChild);
}

let captionBuf = '';
let capFadeTimer = null;
let capClearTimer = null;

function clearCaptionTimers() {
    if (capFadeTimer) {
        clearTimeout(capFadeTimer);
        capFadeTimer = null;
    }
    if (capClearTimer) {
        clearTimeout(capClearTimer);
        capClearTimer = null;
    }
}

function updateCaptions(raw) {
    const clean = String(raw || '').replace(/^\[USER\]:|^\[JARVIS\]:|^\[SYSTEM\]:/i, '').trim();
    if (!clean) return;
    const isUser = String(raw).startsWith('[USER]:');
    const box = document.getElementById('cinematic-captions');
    if (!box) return;

    clearCaptionTimers();
    box.style.opacity = '1';

    if (!clean.startsWith(captionBuf) || captionBuf === '' || clean.length < captionBuf.length) {
        box.innerHTML = '';
        captionBuf = '';
    }
    const np = clean.substring(captionBuf.length);
    if (!np.trim()) return;
    captionBuf = clean;
    np.split(/\s+/).filter(Boolean).forEach((w, i) => {
        const s = document.createElement('span');
        s.innerText = w;
        if (isUser) s.classList.add('user-word');
        s.style.animationDelay = `${i * 0.05}s`;
        box.appendChild(s);
    });

    capFadeTimer = setTimeout(() => {
        capFadeTimer = null;
        box.style.opacity = '0';
        capClearTimer = setTimeout(() => {
            capClearTimer = null;
            box.innerHTML = '';
            box.style.opacity = '1';
            captionBuf = '';
        }, 600);
    }, 5000);
}

// ═══════════════════════════════════════
// EVENT WIRING (NO INLINE HANDLERS FOR CSP)
// ═══════════════════════════════════════
document.querySelectorAll('#screen-mode-group [data-screen-mode]').forEach((btn) => {
    btn.addEventListener('click', () => {
        const mode = btn.getAttribute('data-screen-mode');
        if (!mode) return;
        setScreenModeUI(mode);
        sendWS({ event: 'set_screen_mode', mode });
    });
});

document.getElementById('abort-btn')?.addEventListener('click', triggerPanicAbort);
document.getElementById('confirm-approve-btn')?.addEventListener('click', () => resolveConfirmation(true));
document.getElementById('confirm-deny-btn')?.addEventListener('click', () => resolveConfirmation(false));
document.getElementById('pin-btn')?.addEventListener('click', toggleAlwaysOnTop);
document.getElementById('minimize-btn')?.addEventListener('click', minimizeInterface);
document.getElementById('power-toggle-btn')?.addEventListener('click', togglePowerState);
document.getElementById('shutdown-btn')?.addEventListener('click', shutdownJarvis);
document.getElementById('jarvis-coin')?.addEventListener('click', maximizeInterface);

// Connect via authenticated preload IPC discovery
connectWebSocket();
