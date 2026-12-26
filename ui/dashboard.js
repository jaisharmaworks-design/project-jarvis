/* ═══════════════════════════════════════════════════════════════════════════
   JARVIS MISSION CONTROL HUD DASHBOARD CONTROLLER
   Structured WebSocket events (direct IPC, no legacy string parser)
   ═══════════════════════════════════════════════════════════════════════════ */

function sendHudWS(obj) {
    if (typeof window.sendWS === 'function') {
        window.sendWS(obj);
        return true;
    }
    if (window.ws && typeof WebSocket !== 'undefined' && window.ws.readyState === WebSocket.OPEN) {
        window.ws.send(JSON.stringify(obj));
        return true;
    }
    return false;
}

function isHudWsOpen() {
    return !!(window.ws && typeof WebSocket !== 'undefined' && window.ws.readyState === WebSocket.OPEN);
}

function toggleMissionControl() {
    const modal = document.getElementById('mission-control-modal');
    if (!modal) return;
    if (modal.classList.contains('active')) {
        modal.classList.remove('active');
    } else {
        modal.classList.add('active');
        refreshAllHudData();
    }
}

function openProfilesHud() {
    const modal = document.getElementById('mission-control-modal');
    if (modal && !modal.classList.contains('active')) {
        modal.classList.add('active');
        refreshAllHudData();
    }
    const personaBtn = document.querySelector('.hud-tab-btn[data-hud-tab="persona"]');
    switchHudTab('persona', personaBtn);
    const input = document.getElementById('new-profile-input');
    if (input && typeof input.focus === 'function') input.focus();
}

function refreshAllHudData() {
    refreshProfiles();
    refreshNotes();
    refreshReminders();
    refreshTasks();
}

function switchHudTab(tabName, btnEl) {
    const panels = document.querySelectorAll('.hud-panel');
    panels.forEach(p => p.classList.remove('active'));

    const btns = document.querySelectorAll('.hud-tab-btn');
    btns.forEach(b => b.classList.remove('active'));

    const selectedPanel = document.getElementById('hud-tab-' + tabName);
    if (selectedPanel) {
        selectedPanel.classList.add('active');
    }

    if (btnEl) btnEl.classList.add('active');

    if (tabName === 'notes') refreshNotes();
    else if (tabName === 'reminders') refreshReminders();
    else if (tabName === 'tasks') refreshTasks();
    else if (tabName === 'persona') refreshProfiles();
    else if (tabName === 'memory') filterMemories();
}

// ─── STRUCTURED PERSONA / MEMORY / WORKSPACE CONTROLS ────────────────────────

function setPersonaMode(mode, chipEl) {
    const chips = document.querySelectorAll('#speaking-mode-chips .hud-chip');
    chips.forEach(c => c.classList.remove('active'));
    if (chipEl) chipEl.classList.add('active');

    sendHudWS({ event: 'update_persona', speaking_mode: String(mode || 'casual') });
}

function updateHumor(val) {
    const num = Math.max(0, Math.min(100, Number(val) || 0));
    const label = document.getElementById('humor-val');
    if (label) label.innerText = num + '%';
    sendHudWS({ event: 'update_persona', humor_level: num });
}

function saveUserTitle() {
    const input = document.getElementById('user-title-input');
    const title = input ? input.value.trim() : '';
    if (title) {
        sendHudWS({ event: 'update_persona', user_address: title });
    }
}

function filterMemories() {
    const input = document.getElementById('memory-search-input');
    const query = input ? input.value.trim() : '';
    sendHudWS({ event: 'recall_memory', query, limit: 20 });
}

function handleMemoryData(data) {
    const list = document.getElementById('memory-results-list');
    if (!list) return;
    list.innerHTML = '';
    const memories = Array.isArray(data?.memories) ? data.memories : [];
    if (memories.length === 0) {
        const empty = document.createElement('li');
        empty.className = 'hud-empty';
        empty.textContent = data?.query
            ? `No saved memories matching "${data.query}".`
            : 'No memories stored for this profile yet.';
        list.appendChild(empty);
        return;
    }

    memories.forEach((mem) => {
        const li = document.createElement('li');
        li.className = 'hud-item';

        const main = document.createElement('div');
        main.className = 'hud-item-main';

        const title = document.createElement('div');
        title.className = 'hud-item-title';
        title.textContent = String(mem.fact || mem.content || mem.key || '');
        main.appendChild(title);

        const meta = document.createElement('div');
        meta.className = 'hud-item-meta';
        if (mem.category) {
            const badge = document.createElement('span');
            badge.className = 'hud-badge';
            badge.textContent = String(mem.category);
            meta.appendChild(badge);
        }
        if (mem.created_at) {
            const ts = document.createElement('span');
            ts.textContent = String(mem.created_at);
            meta.appendChild(ts);
        }
        if (meta.children.length > 0) {
            main.appendChild(meta);
        }
        li.appendChild(main);
        list.appendChild(li);
    });
}

function launchWorkspace(mode) {
    const safeMode = (mode === 'coding' || mode === 'research' || mode === 'focus') ? mode : 'coding';
    sendHudWS({ event: 'launch_workspace', mode: safeMode });
}

// ─── TASKS ───────────────────────────────────────────────────────────────────

function refreshTasks() {
    sendHudWS({ event: 'get_tasks' });
}

function addHudTask() {
    const input = document.getElementById('new-task-input');
    if (!input) return;
    const taskName = input.value.trim();
    if (!taskName) return;

    if (isHudWsOpen()) {
        sendHudWS({ event: 'add_task', task_name: taskName, priority: 'medium' });
    } else {
        const list = document.getElementById('task-list');
        if (list) {
            const li = document.createElement('li');
            li.className = 'hud-item';
            li.textContent = taskName;
            list.prepend(li);
        }
    }
    input.value = '';
}

function completeHudTask(id) {
    if (id === undefined || id === null) return;
    sendHudWS({ event: 'complete_task', id });
}

function handleTasksData(data) {
    const list = document.getElementById('task-list');
    if (!list) return;
    list.innerHTML = '';
    const tasks = Array.isArray(data?.tasks) ? data.tasks : [];
    if (tasks.length === 0) {
        const empty = document.createElement('li');
        empty.className = 'hud-empty';
        empty.textContent = 'No pending tasks for this profile.';
        list.appendChild(empty);
        return;
    }
    tasks.forEach(task => {
        const li = document.createElement('li');
        li.className = 'hud-item';

        const row = document.createElement('div');
        row.className = 'hud-item-row';

        const main = document.createElement('div');
        main.className = 'hud-item-main';

        const title = document.createElement('div');
        title.className = 'hud-item-title';
        title.textContent = String(task.task_name || '');
        main.appendChild(title);

        const meta = document.createElement('div');
        meta.className = 'hud-item-meta';
        const badge = document.createElement('span');
        badge.className = 'hud-badge';
        badge.textContent = String(task.priority || 'medium');
        meta.appendChild(badge);
        if (task.category) {
            const cat = document.createElement('span');
            cat.textContent = String(task.category);
            meta.appendChild(cat);
        }
        main.appendChild(meta);

        const actions = document.createElement('div');
        actions.className = 'hud-item-actions';
        if (task.id !== undefined && task.id !== null) {
            const doneBtn = document.createElement('button');
            doneBtn.className = 'hud-mini-btn';
            doneBtn.textContent = 'Done';
            doneBtn.title = 'Complete task';
            doneBtn.addEventListener('click', () => completeHudTask(task.id));
            actions.appendChild(doneBtn);
        }

        row.appendChild(main);
        row.appendChild(actions);
        li.appendChild(row);
        list.appendChild(li);
    });
}

// ─── NOTES ───────────────────────────────────────────────────────────────────

function refreshNotes(queryOverride) {
    const input = document.getElementById('notes-search-input');
    const query = typeof queryOverride === 'string'
        ? queryOverride
        : (input ? input.value.trim() : '');
    sendHudWS({ event: 'get_notes', query });
}

function addHudNote() {
    const titleInput = document.getElementById('note-title-input');
    const categoryInput = document.getElementById('note-category-input');
    const contentInput = document.getElementById('note-content-input');
    if (!contentInput) return;
    const content = contentInput.value.trim();
    if (!content) return;

    const title = (titleInput && titleInput.value.trim()) ? titleInput.value.trim() : 'Note';
    const category = (categoryInput && categoryInput.value) ? categoryInput.value : 'study';

    sendHudWS({ event: 'add_note', title, content, category });
    contentInput.value = '';
    if (titleInput) titleInput.value = '';
}

function deleteHudNote(id) {
    if (id === undefined || id === null) return;
    sendHudWS({ event: 'delete_note', id });
}

function handleNotesData(data) {
    const list = document.getElementById('notes-list');
    if (!list) return;
    list.innerHTML = '';
    const notes = Array.isArray(data?.notes) ? data.notes : [];
    if (notes.length === 0) {
        const empty = document.createElement('li');
        empty.className = 'hud-empty';
        empty.textContent = 'No notes saved for this profile yet.';
        list.appendChild(empty);
        return;
    }
    notes.forEach(note => {
        const li = document.createElement('li');
        li.className = 'hud-item';

        const row = document.createElement('div');
        row.className = 'hud-item-row';

        const main = document.createElement('div');
        main.className = 'hud-item-main';

        const title = document.createElement('div');
        title.className = 'hud-item-title';
        title.textContent = String(note.title || 'Note');
        main.appendChild(title);

        const content = document.createElement('div');
        content.className = 'hud-item-content';
        content.textContent = String(note.content || '');
        main.appendChild(content);

        const meta = document.createElement('div');
        meta.className = 'hud-item-meta';
        const cat = document.createElement('span');
        cat.className = 'hud-badge';
        cat.textContent = String(note.category || 'study');
        meta.appendChild(cat);
        if (note.created_at) {
            const ts = document.createElement('span');
            ts.textContent = String(note.created_at);
            meta.appendChild(ts);
        }
        main.appendChild(meta);

        const actions = document.createElement('div');
        actions.className = 'hud-item-actions';
        if (note.id !== undefined && note.id !== null) {
            const delBtn = document.createElement('button');
            delBtn.className = 'hud-mini-btn danger';
            delBtn.textContent = 'Delete';
            delBtn.title = 'Delete note';
            delBtn.addEventListener('click', () => deleteHudNote(note.id));
            actions.appendChild(delBtn);
        }

        row.appendChild(main);
        row.appendChild(actions);
        li.appendChild(row);
        list.appendChild(li);
    });
}

// ─── REMINDERS ───────────────────────────────────────────────────────────────

function refreshReminders() {
    sendHudWS({ event: 'get_reminders' });
}

function addHudReminder() {
    const textInput = document.getElementById('reminder-text-input');
    const delayInput = document.getElementById('reminder-delay-input');
    const unitSelect = document.getElementById('reminder-unit-select');
    if (!textInput) return;
    const reminderText = textInput.value.trim();
    if (!reminderText) return;

    const rawVal = delayInput ? parseFloat(delayInput.value) : 5;
    const amount = Number.isFinite(rawVal) && rawVal > 0 ? rawVal : 5;
    const unit = unitSelect ? unitSelect.value : 'minutes';
    const payload = {
        event: 'add_reminder',
        reminder_text: reminderText,
        minutes: unit === 'minutes' ? amount : 0,
        seconds: unit === 'seconds' ? amount : 0
    };
    sendHudWS(payload);
    textInput.value = '';
}

function completeHudReminder(id) {
    if (id === undefined || id === null) return;
    sendHudWS({ event: 'complete_reminder', id });
}

function deleteHudReminder(id) {
    if (id === undefined || id === null) return;
    sendHudWS({ event: 'delete_reminder', id });
}

function handleRemindersData(data) {
    const list = document.getElementById('reminders-list');
    if (!list) return;
    list.innerHTML = '';
    const reminders = Array.isArray(data?.reminders) ? data.reminders : [];
    if (reminders.length === 0) {
        const empty = document.createElement('li');
        empty.className = 'hud-empty';
        empty.textContent = 'No active reminders for this profile.';
        list.appendChild(empty);
        return;
    }
    reminders.forEach(rem => {
        const li = document.createElement('li');
        li.className = 'hud-item';

        const row = document.createElement('div');
        row.className = 'hud-item-row';

        const main = document.createElement('div');
        main.className = 'hud-item-main';

        const title = document.createElement('div');
        title.className = 'hud-item-title';
        title.textContent = String(rem.reminder_text || '');
        main.appendChild(title);

        const meta = document.createElement('div');
        meta.className = 'hud-item-meta';
        const badge = document.createElement('span');
        badge.className = 'hud-badge';
        badge.textContent = String(rem.status || 'active');
        meta.appendChild(badge);
        if (rem.remind_at) {
            const at = document.createElement('span');
            at.textContent = 'Due: ' + String(rem.remind_at);
            meta.appendChild(at);
        }
        main.appendChild(meta);

        const actions = document.createElement('div');
        actions.className = 'hud-item-actions';
        if (rem.id !== undefined && rem.id !== null) {
            const doneBtn = document.createElement('button');
            doneBtn.className = 'hud-mini-btn';
            doneBtn.textContent = 'Done';
            doneBtn.title = 'Mark reminder complete';
            doneBtn.addEventListener('click', () => completeHudReminder(rem.id));
            actions.appendChild(doneBtn);

            const delBtn = document.createElement('button');
            delBtn.className = 'hud-mini-btn danger';
            delBtn.textContent = 'Delete';
            delBtn.title = 'Delete reminder';
            delBtn.addEventListener('click', () => deleteHudReminder(rem.id));
            actions.appendChild(delBtn);
        }

        row.appendChild(main);
        row.appendChild(actions);
        li.appendChild(row);
        list.appendChild(li);
    });
}

let reminderToastTimer = null;
function handleReminderDue(reminder) {
    const toast = document.getElementById('reminder-toast');
    const textEl = document.getElementById('reminder-toast-text');
    if (textEl) {
        const msg = reminder && reminder.reminder_text ? String(reminder.reminder_text) : 'Reminder due now';
        textEl.textContent = msg;
    }
    if (toast) {
        toast.classList.add('visible');
        if (reminderToastTimer) clearTimeout(reminderToastTimer);
        reminderToastTimer = setTimeout(() => {
            toast.classList.remove('visible');
        }, 10000);
    }
}

function dismissReminderToast() {
    const toast = document.getElementById('reminder-toast');
    if (toast) toast.classList.remove('visible');
    if (reminderToastTimer) {
        clearTimeout(reminderToastTimer);
        reminderToastTimer = null;
    }
}

// ─── PROFILES ────────────────────────────────────────────────────────────────

function refreshProfiles() {
    sendHudWS({ event: 'get_profiles' });
}

function switchProfile(profileName, userAddress) {
    const name = String(profileName || '').trim();
    if (!name) return;
    const payload = { event: 'switch_profile', profile: name };
    if (userAddress && String(userAddress).trim()) {
        payload.user_address = String(userAddress).trim();
    }
    sendHudWS(payload);
}

function createOrSwitchProfile() {
    const nameInput = document.getElementById('new-profile-input');
    const addrInput = document.getElementById('new-profile-address');
    if (!nameInput) return;
    const name = nameInput.value.trim();
    if (!name) return;
    const addr = addrInput ? addrInput.value.trim() : '';
    switchProfile(name, addr);
    nameInput.value = '';
    if (addrInput) addrInput.value = '';
}

function renderProfileChips(profiles, activeProfile) {
    const badge = document.getElementById('active-profile-badge');
    if (badge && activeProfile) {
        badge.textContent = String(activeProfile);
    }

    const container = document.getElementById('profile-chip-list');
    if (!container) return;
    container.innerHTML = '';

    const list = Array.isArray(profiles) && profiles.length > 0
        ? profiles
        : [{ name: activeProfile || 'default' }];

    list.forEach(item => {
        const name = typeof item === 'string' ? item : (item.name || item.profile || 'default');
        const displayName = (typeof item === 'object' && item.display_name) ? item.display_name : name;
        const btn = document.createElement('button');
        btn.className = 'hud-chip' + (name === activeProfile ? ' active' : '');
        btn.textContent = String(displayName);
        btn.addEventListener('click', () => switchProfile(name));
        container.appendChild(btn);
    });
}

function handleProfilesData(data) {
    const active = data?.active_profile || 'default';
    const profiles = Array.isArray(data?.profiles) ? data.profiles : [];
    renderProfileChips(profiles, active);
}

function handleProfileChanged(data) {
    const active = data?.profile || 'default';
    const badge = document.getElementById('active-profile-badge');
    if (badge) badge.textContent = String(active);

    if (data?.persona) {
        const p = data.persona;
        const titleInput = document.getElementById('user-title-input');
        if (titleInput && typeof p.user_address === 'string') {
            titleInput.value = p.user_address;
        }
        const humorVal = document.getElementById('humor-val');
        const humorRange = document.getElementById('humor-range-input');
        if (p.humor_level !== undefined) {
            if (humorVal) humorVal.textContent = `${p.humor_level}%`;
            if (humorRange) humorRange.value = String(p.humor_level);
        }
        if (p.speaking_mode) {
            document.querySelectorAll('#speaking-mode-chips .hud-chip').forEach(chip => {
                chip.classList.toggle('active', chip.getAttribute('data-mode') === p.speaking_mode);
            });
        }
    }

    refreshAllHudData();
}

function sendQuickCmd(cmd) {
    sendHudWS({ event: 'chat_input', text: cmd });
}

// ─── DOM EVENT WIRING (NO INLINE HANDLERS FOR CSP) ──────────────────────────

document.getElementById('profile-badge-btn')?.addEventListener('click', openProfilesHud);
document.getElementById('hud-toggle-btn')?.addEventListener('click', toggleMissionControl);
document.getElementById('hud-close-btn')?.addEventListener('click', toggleMissionControl);
document.getElementById('mission-control-modal')?.addEventListener('click', (e) => {
    if (e.target && e.target.id === 'mission-control-modal') toggleMissionControl();
});
document.getElementById('reminder-toast-close-btn')?.addEventListener('click', dismissReminderToast);

document.querySelectorAll('.hud-tab-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
        const tab = btn.getAttribute('data-hud-tab');
        if (tab) switchHudTab(tab, btn);
    });
});

document.getElementById('refresh-profiles-btn')?.addEventListener('click', refreshProfiles);
document.getElementById('switch-profile-btn')?.addEventListener('click', createOrSwitchProfile);

document.querySelectorAll('#speaking-mode-chips .hud-chip').forEach((chip) => {
    chip.addEventListener('click', () => {
        const mode = chip.getAttribute('data-mode');
        if (mode) setPersonaMode(mode, chip);
    });
});

const humorInputEl = document.getElementById('humor-range-input');
if (humorInputEl) {
    humorInputEl.addEventListener('input', () => {
        const lbl = document.getElementById('humor-val');
        if (lbl) lbl.innerText = humorInputEl.value + '%';
    });
    humorInputEl.addEventListener('change', () => updateHumor(humorInputEl.value));
}

document.getElementById('save-user-title-btn')?.addEventListener('click', saveUserTitle);
document.getElementById('refresh-notes-btn')?.addEventListener('click', () => refreshNotes());
document.getElementById('search-notes-btn')?.addEventListener('click', () => refreshNotes());
document.getElementById('notes-search-input')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') refreshNotes();
});
document.getElementById('add-note-btn')?.addEventListener('click', addHudNote);

document.getElementById('refresh-reminders-btn')?.addEventListener('click', refreshReminders);
document.getElementById('add-reminder-btn')?.addEventListener('click', addHudReminder);

document.getElementById('recall-memory-btn')?.addEventListener('click', filterMemories);
document.getElementById('memory-search-input')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') filterMemories();
});

document.getElementById('add-task-btn')?.addEventListener('click', addHudTask);
document.getElementById('quick-list-tasks-btn')?.addEventListener('click', () => sendQuickCmd('list tasks'));
document.getElementById('quick-weather-btn')?.addEventListener('click', () => sendQuickCmd('what is the weather today'));

document.querySelectorAll('#hud-tab-desktop [data-workspace]').forEach((btn) => {
    btn.addEventListener('click', () => {
        const mode = btn.getAttribute('data-workspace');
        if (mode) launchWorkspace(mode);
    });
});

window.toggleMissionControl = toggleMissionControl;
window.openProfilesHud = openProfilesHud;
window.switchHudTab = switchHudTab;
window.setPersonaMode = setPersonaMode;
window.updateHumor = updateHumor;
window.saveUserTitle = saveUserTitle;
window.filterMemories = filterMemories;
window.handleMemoryData = handleMemoryData;
window.refreshTasks = refreshTasks;
window.addHudTask = addHudTask;
window.completeHudTask = completeHudTask;
window.refreshNotes = refreshNotes;
window.addHudNote = addHudNote;
window.deleteHudNote = deleteHudNote;
window.refreshReminders = refreshReminders;
window.addHudReminder = addHudReminder;
window.completeHudReminder = completeHudReminder;
window.deleteHudReminder = deleteHudReminder;
window.dismissReminderToast = dismissReminderToast;
window.refreshProfiles = refreshProfiles;
window.switchProfile = switchProfile;
window.createOrSwitchProfile = createOrSwitchProfile;
window.launchWorkspace = launchWorkspace;
window.sendQuickCmd = sendQuickCmd;
window.handleNotesData = handleNotesData;
window.handleRemindersData = handleRemindersData;
window.handleTasksData = handleTasksData;
window.handleProfilesData = handleProfilesData;
window.handleProfileChanged = handleProfileChanged;
window.handleReminderDue = handleReminderDue;
