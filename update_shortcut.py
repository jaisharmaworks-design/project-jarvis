import os
import sys


def get_windows_known_desktop():
    """Resolve the active Windows Desktop folder via Shell API without spawning a console."""
    try:
        from win32com.shell import shell as win_shell, shellcon
        path = win_shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0)
        if path:
            return path
    except Exception:
        pass
    try:
        import win32com.client
        wsh = win32com.client.Dispatch("WScript.Shell")
        path = wsh.SpecialFolders("Desktop")
        if path:
            return path
    except Exception:
        pass
    return None


def get_candidate_desktop_dirs():
    """Return deduplicated candidate Desktop directories."""
    candidates = []
    known = get_windows_known_desktop()
    if known:
        candidates.append(known)

    user_profile = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    candidates.append(os.path.join(user_profile, "OneDrive", "Desktop"))
    candidates.append(os.path.join(user_profile, "Desktop"))
    candidates.append(os.path.expanduser(os.path.join("~", "OneDrive", "Desktop")))
    candidates.append(os.path.expanduser(os.path.join("~", "Desktop")))

    seen = set()
    unique = []
    for path in candidates:
        if not path:
            continue
        norm = os.path.normcase(os.path.abspath(path))
        if norm not in seen:
            seen.add(norm)
            unique.append(os.path.abspath(path))
    return unique


def is_accessible_dir(path):
    try:
        if not os.path.isdir(path):
            return False
        with os.scandir(path):
            return True
    except (PermissionError, OSError):
        return False


def remove_legacy_jarvis_shortcuts(desktop_dirs):
    """Remove Jarvis.lnk, Jarvis 2.lnk, and any legacy Jarvis*.lnk across Desktop folders."""
    removed = []
    for desk in desktop_dirs:
        if not is_accessible_dir(desk):
            continue
        try:
            with os.scandir(desk) as entries:
                for entry in entries:
                    name_lower = entry.name.lower()
                    if name_lower.startswith("jarvis") and name_lower.endswith(".lnk"):
                        try:
                            os.remove(entry.path)
                            removed.append(entry.path)
                            print(f"[CLEANUP] Removed legacy shortcut: {entry.path}")
                        except (PermissionError, OSError) as exc:
                            print(f"[WARN] Could not remove {entry.path}: {exc}")
        except (PermissionError, OSError) as exc:
            print(f"[WARN] Skipping inaccessible folder {desk}: {exc}")
    return removed


def create_native_shortcut(shortcut_path, target_exe, desktop_app_dir, icon_path, description="JARVIS AI Assistant"):
    try:
        import win32com.client
        shell = win32com.client.Dispatch("WScript.Shell")
        shortcut = shell.CreateShortCut(shortcut_path)
        shortcut.TargetPath = target_exe
        shortcut.Arguments = f'"{desktop_app_dir}"'
        shortcut.WorkingDirectory = desktop_app_dir
        shortcut.Description = description
        shortcut.IconLocation = f"{icon_path},0"
        shortcut.WindowStyle = 1
        shortcut.save()
        print(f"[SUCCESS] Created native shortcut at: {shortcut_path}")
        return True
    except Exception as exc:
        print(f"[ERROR] Failed to create shortcut {shortcut_path}: {exc}")
        return False


def main():
    project_dir = os.path.dirname(os.path.abspath(__file__))
    desktop_app_dir = os.path.join(project_dir, "desktop")
    electron_exe = os.path.join(desktop_app_dir, "node_modules", "electron", "dist", "electron.exe")
    icon_path = os.path.join(desktop_app_dir, "jarvis.ico")

    if not os.path.exists(electron_exe):
        print(f"[ERROR] Electron executable not found at: {electron_exe}")
        return 1

    if not os.path.exists(icon_path):
        print(f"[WARN] Icon not found yet at: {icon_path} (setting IconLocation anyway)")

    desktop_dirs = get_candidate_desktop_dirs()
    remove_legacy_jarvis_shortcuts(desktop_dirs)

    active_desktop = None
    for desk in desktop_dirs:
        if is_accessible_dir(desk):
            active_desktop = desk
            break

    if active_desktop is None:
        active_desktop = desktop_dirs[0]
        os.makedirs(active_desktop, exist_ok=True)

    shortcut_path = os.path.join(active_desktop, "JARVIS.lnk")
    ok = create_native_shortcut(
        shortcut_path=shortcut_path,
        target_exe=electron_exe,
        desktop_app_dir=desktop_app_dir,
        icon_path=icon_path,
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
