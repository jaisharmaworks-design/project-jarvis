const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('jarvisOverlay', {
  onCursorCmd: (callback) => {
    if (typeof callback !== 'function') {
      return () => {};
    }
    const listener = (_event, payload) => {
      try {
        callback(payload);
      } catch (err) {
        console.error('[overlay_preload] onCursorCmd error:', err);
      }
    };
    ipcRenderer.on('jarvis:cursor-cmd', listener);
    return () => {
      ipcRenderer.removeListener('jarvis:cursor-cmd', listener);
    };
  },
});
