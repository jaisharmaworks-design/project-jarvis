'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');
const { physicalToOverlayDip, rectToOverlayDip } = require('./desktop/coord_utils');

function createClassList() {
    const set = new Set();
    return {
        add: (...cls) => cls.forEach(c => set.add(c)),
        remove: (...cls) => cls.forEach(c => set.delete(c)),
        contains: (c) => set.has(c),
        toggle: (c, force) => {
            if (force === undefined) {
                if (set.has(c)) { set.delete(c); return false; }
                set.add(c); return true;
            }
            if (force) { set.add(c); return true; }
            set.delete(c); return false;
        },
        [Symbol.iterator]: () => set.values(),
        toString: () => Array.from(set).join(' ')
    };
}

function makeElement(tag = 'div', id = '') {
    const children = [];
    const attrs = {};
    const listeners = {};
    let _textContent = '';
    let _innerHTML = '';
    const el = {
        tagName: String(tag).toUpperCase(),
        id,
        className: '',
        classList: createClassList(),
        style: {},
        value: '',
        hidden: false,
        disabled: false,
        scrollHeight: 24,
        scrollTop: 0,
        offsetLeft: 0,
        offsetWidth: 80,
        children,
        set innerText(v) { _textContent = String(v); },
        get innerText() { return _textContent; },
        set textContent(v) {
            _textContent = String(v);
            _innerHTML = _textContent
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;');
        },
        get textContent() { return _textContent; },
        set innerHTML(v) {
            _innerHTML = String(v);
            if (_innerHTML === '') children.length = 0;
        },
        get innerHTML() { return _innerHTML; },
        appendChild: (child) => { children.push(child); return child; },
        prepend: (child) => { children.unshift(child); return child; },
        removeChild: (child) => {
            const idx = children.indexOf(child);
            if (idx >= 0) children.splice(idx, 1);
            return child;
        },
        addEventListener: (ev, fn) => {
            if (!listeners[ev]) listeners[ev] = [];
            listeners[ev].push(fn);
        },
        dispatchEvent: (ev) => {
            (listeners[ev.type] || []).forEach(fn => fn(ev));
        },
        click: () => {
            (listeners.click || []).forEach(fn => fn({ type: 'click', target: el }));
        },
        setAttribute: (k, v) => { attrs[k] = String(v); },
        getAttribute: (k) => attrs[k] ?? null,
        querySelector: () => null,
        focus: () => {},
        getContext: (kind) => {
            if (id === 'fluid-canvas' && (kind === 'webgl' || kind === 'experimental-webgl')) {
                return {
                    VERTEX_SHADER: 0x8B31,
                    FRAGMENT_SHADER: 0x8B30,
                    ARRAY_BUFFER: 0x8892,
                    STATIC_DRAW: 0x88E4,
                    FLOAT: 0x1406,
                    COMPILE_STATUS: 0x8B81,
                    TRIANGLE_STRIP: 0x0005,
                    createShader: () => ({}),
                    shaderSource: () => {},
                    compileShader: () => {},
                    getShaderParameter: () => true,
                    getShaderInfoLog: () => '',
                    createProgram: () => ({}),
                    attachShader: () => {},
                    linkProgram: () => {},
                    useProgram: () => {},
                    createBuffer: () => ({}),
                    bindBuffer: () => {},
                    bufferData: () => {},
                    getAttribLocation: () => 0,
                    enableVertexAttribArray: () => {},
                    vertexAttribPointer: () => {},
                    getUniformLocation: () => ({}),
                    viewport: () => {},
                    uniform1f: () => {},
                    uniform2f: () => {},
                    uniform3fv: () => {},
                    drawArrays: () => {}
                };
            }
            return null;
        }
    };
    return el;
}

function testHtmlContracts() {
    const html = fs.readFileSync(path.join(__dirname, 'ui', 'index.html'), 'utf8');

    // CSP meta tag check
    const cspMatch = html.match(/<meta\s+http-equiv=["']Content-Security-Policy["']\s+content=(?:"([^"]+)"|'([^']+)')/i);
    const cspContent = cspMatch ? (cspMatch[1] || cspMatch[2] || '') : '';
    assert.ok(cspContent, 'ui/index.html must include a Content-Security-Policy meta tag');
    assert.ok(cspContent.includes("default-src 'self'"), "CSP must restrict default-src to 'self'");
    assert.ok(cspContent.includes("script-src 'self'"), "CSP must restrict script-src to 'self'");
    assert.ok(cspContent.includes('ws://127.0.0.1:*'), 'CSP connect-src must permit ws://127.0.0.1:*');

    // Required lean UI elements
    for (const reqId of [
        'screen-mode-group',
        'screen-status-pill',
        'abort-btn',
        'confirm-banner',
        'confirm-summary',
        'confirm-approve-btn',
        'confirm-deny-btn',
        'memory-results-list',
        'active-profile-badge',
        'notes-list',
        'reminders-list',
        'task-list',
        'fluid-canvas',
    ]) {
        assert.ok(html.includes(`id="${reqId}"`), `ui/index.html missing required #${reqId}`);
    }

    // No inline JS handlers (CSP compliance)
    assert.ok(!/\son(?:click|change|input|keydown|keyup|submit)=/i.test(html), 'ui/index.html must not contain inline event handlers');

    // Dead legacy UI / pipelines must be absent
    for (const deadToken of ['sales_agent', 'Sales Agent', 'AI Company', 'Groq Swarm', 'jarvis_3d.js', '8765', '8000']) {
        assert.ok(!html.includes(deadToken), `ui/index.html still references legacy token: ${deadToken}`);
    }
}

function testCoordUtilsDpiScaling() {
    // 100% DPI: 1920x1080 physical == 1920x1080 DIP
    const disp100 = { bounds: { x: 0, y: 0, width: 1920, height: 1080 } };
    const fn100 = (pt) => ({ x: Math.round(pt.x / 1.0), y: Math.round(pt.y / 1.0) });
    assert.deepStrictEqual(
        physicalToOverlayDip({ x: 960, y: 540 }, disp100, fn100),
        { x: 960, y: 540 },
        '100% DPI midpoint conversion failed'
    );

    // 125% DPI: 1920x1080 physical -> 1536x864 DIP
    const disp125 = { bounds: { x: 0, y: 0, width: 1536, height: 864 } };
    const fn125 = (pt) => ({ x: Math.round(pt.x / 1.25), y: Math.round(pt.y / 1.25) });
    assert.deepStrictEqual(
        physicalToOverlayDip({ x: 1920, y: 1080 }, disp125, fn125),
        { x: 1535, y: 863 },
        '125% DPI bottom-right clamp conversion failed'
    );
    assert.deepStrictEqual(
        physicalToOverlayDip({ x: 960, y: 540 }, disp125, fn125),
        { x: 768, y: 432 },
        '125% DPI midpoint conversion failed'
    );

    // 150% DPI: 1920x1080 physical -> 1280x720 DIP, plus multi-monitor offset
    const disp150Second = { bounds: { x: 1536, y: 0, width: 1280, height: 720 } };
    const fn150 = (pt) => ({ x: Math.round(pt.x / 1.5), y: Math.round(pt.y / 1.5) });
    // Physical x=3264 -> DIP x=2176 -> relative to bounds.x=1536 => 640
    assert.deepStrictEqual(
        physicalToOverlayDip({ x: 3264, y: 540 }, disp150Second, fn150),
        { x: 640, y: 360 },
        '150% DPI multi-monitor relative DIP conversion failed'
    );

    const dipRect = rectToOverlayDip(
        { left: 2604, top: 150, right: 3204, bottom: 450 },
        disp150Second,
        fn150
    );
    assert.deepStrictEqual(
        dipRect,
        { left: 200, top: 100, right: 600, bottom: 300, width: 400, height: 200 },
        '150% DPI rectToOverlayDip conversion failed'
    );
}

async function runMockSuite({ withElectron, delayedIpcReady = false }) {
    const mainCode = fs.readFileSync(path.join(__dirname, 'ui', 'main.js'), 'utf8');
    const dashCode = fs.readFileSync(path.join(__dirname, 'ui', 'dashboard.js'), 'utf8');

    const elements = new Map();
    const getOrCreateEl = (id) => {
        if (!elements.has(id)) elements.set(id, makeElement('div', id));
        return elements.get(id);
    };
    [
        'fluid-canvas', 'audio-wave-bars', 'breath-rings', 'status-text', 'system-status',
        'jarvis-coin', 'chat-input-wrapper', 'mic-status-indicator', 'user-text-input',
        'send-btn', 'chat-log', 'cinematic-captions', 'mission-control-modal', 'pin-btn',
        'shutdown-btn', 'power-toggle-btn', 'minimize-btn', 'active-profile-badge', 'profile-chip-list',
        'new-profile-input', 'new-profile-address', 'notes-search-input', 'note-title-input',
        'note-category-input', 'note-content-input', 'notes-list', 'reminder-text-input',
        'reminder-delay-input', 'reminder-unit-select', 'reminders-list', 'reminder-toast',
        'reminder-toast-text', 'new-task-input', 'task-list', 'user-title-input', 'humor-val',
        'humor-range-input', 'memory-search-input', 'memory-results-list',
        'screen-mode-group', 'screen-status-pill', 'abort-btn',
        'confirm-banner', 'confirm-summary', 'confirm-approve-btn', 'confirm-deny-btn',
        'hud-toggle-btn', 'hud-close-btn', 'profile-badge-btn', 'recall-memory-btn',
        'save-user-title-btn', 'switch-profile-btn', 'refresh-profiles-btn',
        'refresh-notes-btn', 'search-notes-btn', 'add-note-btn',
        'refresh-reminders-btn', 'add-reminder-btn', 'add-task-btn',
        'reminder-toast-close-btn', 'quick-list-tasks-btn', 'quick-weather-btn'
    ].forEach(getOrCreateEl);

    elements.get('confirm-banner').hidden = true;

    const screenButtons = ['auto', 'on_demand', 'off'].map((mode) => {
        const b = makeElement('button');
        b.setAttribute('data-screen-mode', mode);
        if (mode === 'auto') b.classList.add('active');
        return b;
    });

    const speakingChips = ['casual', 'professional', 'focused', 'playful'].map((mode) => {
        const b = makeElement('button');
        b.setAttribute('data-mode', mode);
        if (mode === 'casual') b.classList.add('active');
        return b;
    });

    const workspaceButtons = ['coding', 'research', 'focus'].map((mode) => {
        const b = makeElement('button');
        b.setAttribute('data-workspace', mode);
        return b;
    });

    let rafCounter = 0;
    const cancelledRafs = [];
    let powerCallback = null;
    let pinCallback = null;
    let ipcReadyCallback = null;
    const electronCalls = {
        getIpcConfig: 0,
        windowControl: [],
        minimizeWindow: 0,
        minimizeToTray: 0,
        showWindow: 0,
        quitApp: 0,
        setAlwaysOnTop: [],
        notifyReminderDue: [],
        syncPowerMode: []
    };
    const sentMessages = [];
    const createdWebSockets = [];
    let windowClosedCount = 0;

    class MockWebSocket {
        constructor(url) {
            this.url = url;
            this.readyState = MockWebSocket.CONNECTING;
            this.onopen = null;
            this.onmessage = null;
            this.onclose = null;
            createdWebSockets.push(this);
        }
        send(raw) {
            sentMessages.push(JSON.parse(raw));
        }
    }
    MockWebSocket.CONNECTING = 0;
    MockWebSocket.OPEN = 1;
    MockWebSocket.CLOSED = 3;

    const documentMock = {
        hidden: false,
        body: makeElement('body'),
        getElementById: (id) => getOrCreateEl(id),
        createElement: (tag) => makeElement(tag),
        addEventListener: () => {},
        querySelector: (sel) => {
            if (sel.includes('data-hud-tab')) return makeElement('button');
            return null;
        },
        querySelectorAll: (sel) => {
            if (sel === '#screen-mode-group [data-screen-mode]') return screenButtons;
            if (sel === '#speaking-mode-chips .hud-chip') return speakingChips;
            if (sel === '#hud-tab-desktop [data-workspace]') return workspaceButtons;
            return [];
        }
    };

    const windowMock = {
        innerWidth: 1200,
        innerHeight: 860,
        devicePixelRatio: 1.5, // Verify DPR clamp <= 1.0 in main.js
        addEventListener: () => {},
        close: () => { windowClosedCount++; }
    };

    const expectedWsUrl = withElectron
        ? 'ws://127.0.0.1:54321/?token=testtokenhex&role=ui'
        : 'ws://127.0.0.1:55123/?token=fallbacktok&role=client';

    if (withElectron) {
        windowMock.jarvisDesktop = {
            isElectron: true,
            getIpcConfig: async () => {
                electronCalls.getIpcConfig++;
                if (delayedIpcReady) return null;
                return { port: 54321, token: 'testtokenhex', url: expectedWsUrl };
            },
            onIpcReady: (cb) => {
                ipcReadyCallback = cb;
                return () => {};
            },
            windowControl: (action) => { electronCalls.windowControl.push(action); },
            minimizeWindow: () => { electronCalls.minimizeWindow++; },
            minimizeToTray: () => { electronCalls.minimizeToTray++; },
            hideWindow: () => {},
            showWindow: () => { electronCalls.showWindow++; },
            quitApp: () => { electronCalls.quitApp++; },
            setAlwaysOnTop: async (flag) => {
                electronCalls.setAlwaysOnTop.push(!!flag);
                return !!flag;
            },
            getWindowState: async () => ({ alwaysOnTop: false, powerMode: 'active' }),
            notifyReminderDue: (rem) => { electronCalls.notifyReminderDue.push(rem); },
            syncPowerMode: (mode) => { electronCalls.syncPowerMode.push(mode); },
            onPowerModeChange: (cb) => { powerCallback = cb; return () => {}; },
            onAlwaysOnTopChange: (cb) => { pinCallback = cb; return () => {}; }
        };
    } else {
        windowMock.JARVIS_WS_URL = expectedWsUrl;
    }

    let timerId = 1;
    const context = {
        window: windowMock,
        document: documentMock,
        WebSocket: MockWebSocket,
        performance: { now: () => 100 },
        requestAnimationFrame: () => ++rafCounter,
        cancelAnimationFrame: (id) => { cancelledRafs.push(id); },
        setTimeout: () => timerId++,
        clearTimeout: () => {},
        setInterval: () => timerId++,
        clearInterval: () => {},
        Date,
        Math,
        console,
        Array,
        Object,
        JSON,
        String,
        Number,
        Boolean,
        Float32Array,
        Promise
    };
    windowMock.window = windowMock;
    context.globalThis = context;

    vm.createContext(context);
    vm.runInContext(mainCode, context, { filename: 'ui/main.js' });
    vm.runInContext(dashCode, context, { filename: 'ui/dashboard.js' });

    // Let async getIpcConfig() resolve
    await new Promise((r) => setTimeout(r, 10));

    // Verify DPR clamped <= 1.0 on canvas
    const canvasEl = elements.get('fluid-canvas');
    assert.strictEqual(canvasEl.width, 1200, 'Canvas width must clamp DPR <= 1.0');
    assert.strictEqual(canvasEl.height, 860, 'Canvas height must clamp DPR <= 1.0');

    if (withElectron && delayedIpcReady) {
        assert.strictEqual(createdWebSockets.length, 0, 'Should wait for onIpcReady when getIpcConfig returns null');
        assert.strictEqual(typeof ipcReadyCallback, 'function', 'onIpcReady callback must be registered');
        ipcReadyCallback({ port: 54321, token: 'testtokenhex', url: expectedWsUrl });
    }

    // 1. Authenticated ephemeral WebSocket URL check
    assert.strictEqual(createdWebSockets.length, 1, 'Expected 1 WebSocket instance');
    assert.strictEqual(createdWebSockets[0].url, expectedWsUrl, 'WS must use discovered ephemeral authenticated URL');
    if (withElectron) {
        assert.strictEqual(electronCalls.getIpcConfig, 1, 'Should call jarvisDesktop.getIpcConfig()');
    }

    // 2. Open WS in active mode
    const ws = createdWebSockets[0];
    ws.readyState = MockWebSocket.OPEN;
    ws.onopen();
    const openEvents = sentMessages.map(m => m.event);
    assert.ok(openEvents.includes('sync_pipeline'), 'Should send sync_pipeline on open');
    assert.ok(openEvents.includes('get_notes'), 'Should send get_notes on open');
    assert.ok(openEvents.includes('get_reminders'), 'Should send get_reminders on open');
    assert.ok(openEvents.includes('get_tasks'), 'Should send get_tasks on open');
    assert.ok(openEvents.includes('get_profiles'), 'Should send get_profiles on open');

    // 3. Screen mode controls (#screen-mode-group & #screen-status-pill)
    sentMessages.length = 0;
    screenButtons[1].click(); // on_demand
    assert.ok(screenButtons[1].classList.contains('active'), 'Clicked screen mode chip must become active');
    assert.ok(!screenButtons[0].classList.contains('active'), 'Previous screen mode chip must deactivate');
    assert.deepStrictEqual(sentMessages[0], { event: 'set_screen_mode', mode: 'on_demand' });

    ws.onmessage({ data: JSON.stringify({ event: 'screen_status', mode: 'auto', state: 'paused_privacy', detail: 'desktop_locked' }) });
    const statusPill = elements.get('screen-status-pill');
    assert.ok(statusPill.classList.contains('tone-paused'), 'Privacy pause must apply tone-paused');
    assert.ok(statusPill.textContent.includes('desktop_locked'), 'Privacy pill should display reason');

    ws.onmessage({ data: JSON.stringify({ event: 'screen_status', mode: 'on_demand', state: 'streaming' }) });
    assert.ok(statusPill.classList.contains('tone-streaming'), 'Streaming state must apply tone-streaming');

    // 4. Tier-2 confirmation banner (#confirm-banner, #confirm-approve-btn, #confirm-deny-btn)
    const banner = elements.get('confirm-banner');
    const summaryEl = elements.get('confirm-summary');
    ws.onmessage({
        data: JSON.stringify({
            event: 'confirmation_required',
            action_id: 'act-101',
            summary: 'Run shell command: dir',
            reason: 'run_command_requires_confirmation',
            risk: 'tier2'
        })
    });
    assert.strictEqual(banner.hidden, false, 'confirm-banner must become visible on confirmation_required');
    assert.ok(summaryEl.textContent.includes('Run shell command: dir'));

    sentMessages.length = 0;
    elements.get('confirm-approve-btn').click();
    assert.strictEqual(banner.hidden, true, 'Approving must hide confirm-banner');
    assert.deepStrictEqual(sentMessages[0], { event: 'confirm_action', action_id: 'act-101', approved: true });

    ws.onmessage({
        data: JSON.stringify({
            event: 'confirmation_required',
            action_id: 'act-102',
            summary: 'Delete file outside TEMP',
            reason: 'file_delete_outside_temp',
            risk: 'tier2'
        })
    });
    assert.strictEqual(banner.hidden, false);
    sentMessages.length = 0;
    elements.get('confirm-deny-btn').click();
    assert.strictEqual(banner.hidden, true, 'Denying must hide confirm-banner');
    assert.deepStrictEqual(sentMessages[0], { event: 'confirm_action', action_id: 'act-102', approved: false });

    // 5. Panic abort button (#abort-btn)
    sentMessages.length = 0;
    elements.get('abort-btn').click();
    assert.ok(
        sentMessages.some(m => m.event === 'panic_abort' && m.reason === 'ui_button'),
        '#abort-btn must emit panic_abort with reason=ui_button'
    );

    // 6. Structured HUD events (update_persona, recall_memory, launch_workspace) & XSS safety
    sentMessages.length = 0;
    speakingChips[2].click(); // focused
    assert.deepStrictEqual(sentMessages[0], { event: 'update_persona', speaking_mode: 'focused' });

    sentMessages.length = 0;
    windowMock.updateHumor(85);
    assert.strictEqual(elements.get('humor-val').innerText, '85%');
    assert.deepStrictEqual(sentMessages[0], { event: 'update_persona', humor_level: 85 });

    sentMessages.length = 0;
    elements.get('user-title-input').value = 'Boss';
    elements.get('save-user-title-btn').click();
    assert.deepStrictEqual(sentMessages[0], { event: 'update_persona', user_address: 'Boss' });

    sentMessages.length = 0;
    elements.get('memory-search-input').value = 'arm64';
    elements.get('recall-memory-btn').click();
    assert.deepStrictEqual(sentMessages[0], { event: 'recall_memory', query: 'arm64', limit: 20 });

    ws.onmessage({
        data: JSON.stringify({
            event: 'memory_data',
            profile: 'default',
            query: 'arm64',
            memories: [{ id: 1, content: '<img src=x onerror=alert(1)> ARM64 device', category: 'system', created_at: '2026-12-25' }]
        })
    });
    const memList = elements.get('memory-results-list');
    assert.strictEqual(memList.children.length, 1, 'Should render 1 memory item into #memory-results-list');
    const memTitleHtml = memList.children[0].children[0].children[0].innerHTML;
    assert.ok(!memTitleHtml.includes('<img'), 'Memory content must be escaped via textContent');

    sentMessages.length = 0;
    workspaceButtons[1].click(); // research
    assert.deepStrictEqual(sentMessages[0], { event: 'launch_workspace', mode: 'research' });

    // 7. Dashboard notes/reminders/tasks/profiles & XSS safety
    ws.onmessage({
        data: JSON.stringify({
            event: 'notes_data',
            profile: 'default',
            notes: [{ id: 1, title: '<script>xss</script>', content: 'Study ARM64', category: 'study', created_at: '2026-12-08' }]
        })
    });
    const notesList = elements.get('notes-list');
    assert.strictEqual(notesList.children.length, 1, 'Should render 1 note item');
    const firstNoteHtml = notesList.children[0].children[0].children[0].children[0].innerHTML;
    assert.ok(!firstNoteHtml.includes('<script>'), 'Note title must be escaped via textContent');

    ws.onmessage({
        data: JSON.stringify({
            event: 'reminders_data',
            profile: 'default',
            reminders: [{ id: 7, reminder_text: 'Review notes', remind_at: '2026-12-08 19:00:00', status: 'active' }]
        })
    });
    assert.strictEqual(elements.get('reminders-list').children.length, 1, 'Should render 1 reminder item');

    ws.onmessage({
        data: JSON.stringify({
            event: 'tasks_data',
            profile: 'default',
            tasks: [{ id: 3, task_name: 'Finish M4', priority: 'high', category: 'dev' }]
        })
    });
    assert.strictEqual(elements.get('task-list').children.length, 1, 'Should render 1 task item');

    ws.onmessage({
        data: JSON.stringify({
            event: 'profiles_data',
            active_profile: 'study',
            profiles: [{ name: 'default' }, { name: 'study' }]
        })
    });
    assert.strictEqual(elements.get('active-profile-badge').textContent, 'study', 'Profile badge should update');

    // 8. Reminder due + wake/close/quit events
    ws.onmessage({
        data: JSON.stringify({
            event: 'reminder_due',
            reminder: { id: 7, reminder_text: 'Review notes', remind_at: '2026-12-08 19:00:00', profile: 'default' }
        })
    });
    assert.ok(elements.get('reminder-toast').classList.contains('visible'), 'Reminder toast should be visible');

    if (withElectron) {
        assert.strictEqual(electronCalls.notifyReminderDue.length, 1, 'Electron notifyReminderDue should fire');

        // Power idle / wake cycle
        sentMessages.length = 0;
        powerCallback('idle');
        assert.strictEqual(windowMock.getIsPowerIdle(), true, 'isPowerIdle should become true');
        assert.ok(documentMock.body.classList.contains('power-idle'), 'body should have power-idle class');
        assert.ok(cancelledRafs.length >= 1, 'RAF should be cancelled on idle');
        assert.ok(sentMessages.some(m => m.event === 'enter_idle'), 'enter_idle should be emitted');

        // Reconnect while idle should re-emit enter_idle
        sentMessages.length = 0;
        ws.onopen();
        assert.ok(sentMessages.some(m => m.event === 'enter_idle'), 'ws.onopen while idle must re-emit enter_idle');
        assert.ok(!sentMessages.some(m => m.event === 'sync_pipeline'), 'ws.onopen while idle must not sync_pipeline');

        // Wake back to active
        sentMessages.length = 0;
        const rafBeforeWake = rafCounter;
        powerCallback('active');
        assert.strictEqual(windowMock.getIsPowerIdle(), false, 'isPowerIdle should become false');
        assert.ok(!documentMock.body.classList.contains('power-idle'), 'power-idle class should be removed');
        assert.ok(rafCounter > rafBeforeWake, 'RAF loop should restart on active');
        assert.ok(sentMessages.some(m => m.event === 'wake_up'), 'wake_up should be emitted');

        // UI Pause / Start toggle button + desktop sync + idle_acknowledged sync
        sentMessages.length = 0;
        electronCalls.syncPowerMode.length = 0;
        windowMock.togglePowerState();
        assert.strictEqual(windowMock.getIsPowerIdle(), true, 'togglePowerState should pause JARVIS');
        assert.ok(elements.get('power-toggle-btn').classList.contains('paused'), 'power-toggle-btn should reflect paused state');
        assert.strictEqual(elements.get('status-text').innerText, 'PAUSED', 'status-text should show PAUSED');
        assert.ok(sentMessages.some(m => m.event === 'enter_idle'), 'togglePowerState pause should emit enter_idle');
        assert.deepStrictEqual(electronCalls.syncPowerMode, ['idle'], 'togglePowerState pause should sync idle to desktop host');

        // Backend-initiated wake -> UI wakes without re-emitting wake_up
        sentMessages.length = 0;
        ws.onmessage({ data: JSON.stringify({ event: 'idle_acknowledged', idle: false }) });
        assert.strictEqual(windowMock.getIsPowerIdle(), false, 'idle_acknowledged(false) should wake UI');
        assert.ok(elements.get('power-toggle-btn').classList.contains('active'), 'power-toggle-btn should reflect active state');
        assert.ok(!sentMessages.some(m => m.event === 'wake_up'), 'idle_acknowledged(false) must not echo wake_up');
        assert.deepStrictEqual(electronCalls.syncPowerMode, ['idle', 'active'], 'idle_acknowledged(false) should sync active');

        // Pause again, then Start JARVIS button
        windowMock.togglePowerState();
        assert.strictEqual(windowMock.getIsPowerIdle(), true);
        sentMessages.length = 0;
        windowMock.togglePowerState();
        assert.strictEqual(windowMock.getIsPowerIdle(), false, 'second togglePowerState should start JARVIS');
        assert.ok(sentMessages.some(m => m.event === 'wake_up'), 'togglePowerState start should emit wake_up');

        // Window controls & WS lifecycle events
        windowMock.minimizeInterface();
        assert.strictEqual(electronCalls.minimizeWindow, 1, 'minimizeInterface should call minimizeWindow');

        ws.onmessage({ data: JSON.stringify({ event: 'close_window' }) });
        assert.strictEqual(electronCalls.minimizeToTray, 1, 'close_window should call minimizeToTray in Electron');

        ws.onmessage({ data: JSON.stringify({ event: 'wake_window' }) });
        assert.strictEqual(electronCalls.showWindow, 1, 'wake_window should call showWindow');

        ws.onmessage({ data: JSON.stringify({ event: 'quit_app' }) });
        assert.strictEqual(electronCalls.quitApp, 1, 'quit_app should call quitApp');

        sentMessages.length = 0;
        windowMock.shutdownJarvis();
        assert.ok(sentMessages.some(m => m.event === 'terminate'), 'shutdownJarvis should emit terminate');
        assert.strictEqual(electronCalls.quitApp, 2, 'shutdownJarvis should call quitApp');

        await windowMock.toggleAlwaysOnTop();
        assert.deepStrictEqual(electronCalls.setAlwaysOnTop, [true], 'toggleAlwaysOnTop should invoke Electron IPC');
        assert.ok(elements.get('pin-btn').classList.contains('active'), 'pin-btn should become active');
        pinCallback(false);
        assert.ok(!elements.get('pin-btn').classList.contains('active'), 'pin-btn should sync with main process');
    } else {
        ws.onmessage({ data: JSON.stringify({ event: 'close_window' }) });
        ws.onmessage({ data: JSON.stringify({ event: 'quit_app' }) });
        assert.strictEqual(windowClosedCount, 2, 'Browser fallback should call window.close()');
    }
}

(async () => {
    try {
        testHtmlContracts();
        testCoordUtilsDpiScaling();
        await runMockSuite({ withElectron: true, delayedIpcReady: false });
        await runMockSuite({ withElectron: true, delayedIpcReady: true });
        await runMockSuite({ withElectron: false, delayedIpcReady: false });
        console.log('ALL MOCK UI & COORD TESTS PASSED (Electron immediate + onIpcReady + Fallback modes)');
        process.exit(0);
    } catch (err) {
        console.error('MOCK UI TEST FAILED:', err && err.stack ? err.stack : err);
        process.exit(1);
    }
})();
