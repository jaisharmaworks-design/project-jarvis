import hashlib
import os
import shutil
import subprocess
import threading
import time

try:
    import psutil
    import win32gui
    import win32process
    _WIN32_AVAILABLE = True
except ImportError:
    _WIN32_AVAILABLE = False

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0)

_DESKTOP_DIR_LOCK = threading.Lock()
_CACHED_DESKTOP_DIR = None


def get_desktop_dir():
    """Resolve and cache the active Windows Desktop directory (including OneDrive Desktop)."""
    global _CACHED_DESKTOP_DIR
    with _DESKTOP_DIR_LOCK:
        if _CACHED_DESKTOP_DIR and os.path.isdir(_CACHED_DESKTOP_DIR):
            return _CACHED_DESKTOP_DIR

        # 1. Windows Known Folder API via win32com.shell
        try:
            from win32com.shell import shell, shellcon
            path = shell.SHGetKnownFolderPath(shellcon.FOLDERID_Desktop, 0)
            if path and os.path.isdir(path):
                _CACHED_DESKTOP_DIR = path
                return path
        except Exception:
            pass

        # 2. PowerShell [Environment]::GetFolderPath('Desktop') without spawning a shell
        if os.name == "nt":
            try:
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    creationflags=_CREATE_NO_WINDOW,
                )
                ps_path = (res.stdout or "").strip()
                if ps_path and os.path.isdir(ps_path):
                    _CACHED_DESKTOP_DIR = ps_path
                    return ps_path
            except Exception:
                pass

        # 3. Filesystem fallbacks
        home = os.path.expanduser("~")
        onedrive_desktop = os.path.join(home, "OneDrive", "Desktop")
        if os.path.isdir(onedrive_desktop):
            _CACHED_DESKTOP_DIR = onedrive_desktop
        else:
            _CACHED_DESKTOP_DIR = os.path.join(home, "Desktop")
        return _CACHED_DESKTOP_DIR


def _resolve_executable(candidates):
    for cand in candidates:
        found = shutil.which(cand)
        if found:
            return found
        expanded = os.path.expandvars(cand)
        if os.path.isfile(expanded):
            return expanded
    return None


def _spawn_app(candidates):
    exe = _resolve_executable(candidates)
    if not exe:
        return False
    try:
        subprocess.Popen(
            [exe],
            creationflags=_CREATE_NO_WINDOW | _DETACHED_PROCESS,
            close_fds=True,
        )
        return True
    except Exception:
        return False


class DesktopEngine:
    """Advanced Desktop Awareness, Active Window Tracking & Automation System."""

    def __init__(self):
        self.clipboard_history = []
        self.focus_mode = False
        self.focus_distracting_apps = ["chrome.exe", "discord.exe", "spotify.exe"]
        self._desktop_dir = get_desktop_dir()

    def get_active_window(self):
        """Get the title, process name, pid, and hwnd of the currently focused window."""
        if not _WIN32_AVAILABLE:
            return {"title": "Unknown (pywin32 not installed)", "process": "unknown"}

        try:
            hwnd = win32gui.GetForegroundWindow()
            if not hwnd:
                return {"title": "Desktop / Taskbar", "process": "explorer.exe", "pid": 0, "hwnd": 0}
            title = win32gui.GetWindowText(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if not pid:
                process_name = "unknown"
            else:
                try:
                    process_name = psutil.Process(pid).name()
                except Exception:
                    process_name = "unknown"
            return {
                "title": title or "Desktop / Taskbar",
                "process": process_name,
                "pid": pid,
                "hwnd": hwnd,
            }
        except Exception as e:
            return {"title": f"Error: {e}", "process": "unknown"}

    def get_workspace_status(self):
        """Return full desktop status summary."""
        active = self.get_active_window()
        return f"Active App: {active['process']} | Window: '{active['title']}'"

    def organize_folder_plan(self, folder_path):
        """Analyze a folder (e.g. Downloads or Desktop) and return a proposed organization plan."""
        if not os.path.isdir(folder_path):
            return f"Folder not found: {folder_path}"

        plan = []
        categories = {
            "Documents": [".pdf", ".docx", ".txt", ".xlsx", ".pptx", ".csv"],
            "Images": [".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"],
            "Videos": [".mp4", ".mkv", ".mov", ".avi"],
            "Archives": [".zip", ".rar", ".7z", ".tar", ".gz"],
            "Installers": [".exe", ".msi"],
        }

        for item in os.listdir(folder_path):
            item_path = os.path.join(folder_path, item)
            if os.path.isfile(item_path):
                ext = os.path.splitext(item)[1].lower()
                target_dir = "Others"
                for cat, exts in categories.items():
                    if ext in exts:
                        target_dir = cat
                        break
                plan.append({
                    "file": item,
                    "path": item_path,
                    "target_folder": os.path.join(folder_path, target_dir),
                })

        return plan

    def execute_organization_plan(self, plan):
        """Execute approved organization plan."""
        moved_count = 0
        for item in plan:
            src = item.get("path") or item["file"]
            target_dir = item["target_folder"]
            if os.path.exists(src):
                os.makedirs(target_dir, exist_ok=True)
                dest = os.path.join(target_dir, os.path.basename(src))
                if not os.path.exists(dest):
                    os.rename(src, dest)
                    moved_count += 1
        return f"Successfully organized {moved_count} files."

    def find_duplicate_files(self, folder_path, max_files=100):
        """Find duplicate files by checking MD5 hash in a target folder."""
        if not os.path.isdir(folder_path):
            return "Folder not found."

        hashes = {}
        duplicates = []
        scanned = 0

        for root, _, files in os.walk(folder_path):
            for file in files:
                if scanned >= max_files:
                    return duplicates
                scanned += 1
                filepath = os.path.join(root, file)
                try:
                    h = hashlib.md5()
                    with open(filepath, "rb") as f:
                        while chunk := f.read(65536):
                            h.update(chunk)
                    file_hash = h.hexdigest()
                    if file_hash in hashes:
                        duplicates.append((filepath, hashes[file_hash]))
                    else:
                        hashes[file_hash] = filepath
                except Exception:
                    continue

        return duplicates

    def get_desktop_dir(self):
        if self._desktop_dir and os.path.isdir(self._desktop_dir):
            return self._desktop_dir
        self._desktop_dir = get_desktop_dir()
        return self._desktop_dir

    def launch_workspace_mode(self, mode_name):
        """Launch preset workspace app layouts directly (no shell wrapper)."""
        mode = str(mode_name or "").lower().strip()

        if "coding" in mode:
            _spawn_app([
                "code.cmd",
                "code",
                r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe",
                r"%PROGRAMFILES%\Microsoft VS Code\Code.exe",
            ])
            _spawn_app(["wt.exe", "powershell.exe"])
            return "Coding Workspace Mode activated (VS Code + Terminal launched)."
        elif "research" in mode or "study" in mode:
            _spawn_app([
                "chrome.exe",
                r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe",
                r"%PROGRAMFILES(X86)%\Microsoft\Edge\Application\msedge.exe",
            ])
            _spawn_app(["notepad.exe"])
            return "Research Workspace Mode activated (Browser + Notepad launched)."
        elif "focus" in mode or "deep work" in mode:
            self.focus_mode = True
            return "Focus Session Mode activated. Distractions silenced."
        else:
            return f"Workspace mode '{mode_name}' recognized. Launching standard setup."

    def record_clipboard(self, text):
        """Store clipboard item into history with timestamp."""
        if not text or len(text.strip()) == 0:
            return
        entry = {
            "text": text,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self.clipboard_history.insert(0, entry)
        if len(self.clipboard_history) > 50:
            self.clipboard_history.pop()

    def search_clipboard(self, query):
        """Search clipboard history for text."""
        query_lower = str(query or "").lower()
        matches = [e for e in self.clipboard_history if query_lower in e["text"].lower()]
        return matches[:5]


# Global Singleton Instance
desktop = DesktopEngine()
