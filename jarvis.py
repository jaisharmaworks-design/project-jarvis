import ctypes
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import warnings


def _configure_stdio():
    """Ensure stdout/stderr never fail under pythonw.exe (None streams or cp1252)."""
    for attr in ("stdout", "stderr"):
        stream = getattr(sys, attr, None)
        if stream is None:
            setattr(sys, attr, open(os.devnull, "w", encoding="utf-8", errors="replace"))
        elif hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


_configure_stdio()
warnings.filterwarnings("ignore", message="Error in cpuinfo")

# Enable Per-Monitor DPI Awareness v2 at process startup before GUI/MSS/UIA imports.
from core.win32_input import ensure_dpi_aware

ensure_dpi_aware()

_shutdown_event = threading.Event()
_shutdown_callbacks = []
_shutdown_callbacks_lock = threading.Lock()


def register_shutdown_callback(cb):
    if callable(cb):
        with _shutdown_callbacks_lock:
            _shutdown_callbacks.append(cb)


def _trigger_clean_shutdown(reason):
    already = _shutdown_event.is_set()
    _shutdown_event.set()
    if not already:
        print(f"[Shutdown] {reason}", flush=True)
    with _shutdown_callbacks_lock:
        callbacks = list(_shutdown_callbacks)
    for cb in callbacks:
        try:
            cb()
        except Exception:
            pass


def _handle_shutdown_signal(signum, _frame):
    _trigger_clean_shutdown(f"Received shutdown signal {signum}")
    raise KeyboardInterrupt(f"Received shutdown signal {signum}")


def _install_signal_handlers():
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_shutdown_signal)
            except Exception:
                pass


def _is_pid_alive(pid):
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x00001000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            return bool(ok and exit_code.value == STILL_ACTIVE)
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _start_host_watchdog(host_pid):
    """Terminate headless backend cleanly if parent Electron host crashes or exits."""
    if not host_pid or host_pid <= 0:
        return None

    def _watch():
        if os.name == "nt":
            SYNCHRONIZE = 0x00100000
            PROCESS_QUERY_LIMITED_INFORMATION = 0x00001000
            WAIT_OBJECT_0 = 0
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(
                SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, int(host_pid)
            )
            try:
                while not _shutdown_event.is_set():
                    if handle:
                        res = kernel32.WaitForSingleObject(handle, 200)
                        if res == WAIT_OBJECT_0 or not _is_pid_alive(host_pid):
                            break
                    else:
                        if not _is_pid_alive(host_pid):
                            break
                        time.sleep(0.2)
            finally:
                if handle:
                    kernel32.CloseHandle(handle)
        else:
            while not _shutdown_event.is_set():
                if not _is_pid_alive(host_pid):
                    break
                time.sleep(0.2)

        if not _shutdown_event.is_set():
            _trigger_clean_shutdown(
                f"Parent Electron host (PID {host_pid}) exited; stopping backend."
            )
            time.sleep(0.2)
            os._exit(0)

    t = threading.Thread(target=_watch, name="HostProcessWatchdog", daemon=True)
    t.start()
    return t


def _terminate_process_tree(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            proc.terminate()
            proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def launch_native_desktop(ipc_port=None, ipc_token=None):
    """Launch the native Electron desktop window (no browser, no CMD window)."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    desktop_dir = os.path.join(base_dir, "desktop")
    electron_exe = os.path.join(desktop_dir, "node_modules", "electron", "dist", "electron.exe")
    if os.path.exists(electron_exe):
        print("[System] Launching JARVIS Native Desktop App...", flush=True)
        env = {
            **os.environ,
            "JARVIS_MANAGED_BACKEND": "1",
            "JARVIS_BACKEND_PID": str(os.getpid()),
        }
        if ipc_port:
            env["JARVIS_IPC_PORT"] = str(int(ipc_port))
        if ipc_token:
            env["JARVIS_IPC_TOKEN"] = str(ipc_token)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return subprocess.Popen(
            [electron_exe, desktop_dir],
            cwd=desktop_dir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
    return None


def main():
    _install_signal_handlers()
    headless = "--headless" in sys.argv

    raw_host_pid = os.environ.get("JARVIS_HOST_PID", "").strip()
    if headless and raw_host_pid.isdigit():
        _start_host_watchdog(int(raw_host_pid))

    print("==========================================", flush=True)
    print("        BOOTING JARVIS PROTOCOLS          ", flush=True)
    print("==========================================", flush=True)

    # Ensure ephemeral IPC token exists in process memory (never written to disk)
    ipc_token = os.environ.get("JARVIS_IPC_TOKEN", "").strip()
    if not ipc_token:
        ipc_token = secrets.token_hex(32)
        os.environ["JARVIS_IPC_TOKEN"] = ipc_token

    prebound_sock = None
    electron_proc = None

    if not headless and not _shutdown_event.is_set():
        # Pre-bind ephemeral 127.0.0.1:0 socket BEFORE spawning Electron so there is zero port race
        prebound_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        prebound_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        prebound_sock.bind(("127.0.0.1", 0))
        prebound_sock.listen(16)
        ipc_port = prebound_sock.getsockname()[1]

        electron_proc = launch_native_desktop(ipc_port=ipc_port, ipc_token=ipc_token)
        if electron_proc is not None:
            def _watch_desktop():
                electron_proc.wait()
                if not _shutdown_event.is_set():
                    _trigger_clean_shutdown("Native Desktop window exited; shutting down backend.")
                    time.sleep(0.2)
                    os._exit(0)

            threading.Thread(target=_watch_desktop, name="DesktopProcessWatchdog", daemon=True).start()

    if _shutdown_event.is_set():
        if prebound_sock is not None:
            try:
                prebound_sock.close()
            except Exception:
                pass
        _terminate_process_tree(electron_proc)
        sys.exit(0)

    print("[System] Loading AI Brain...", flush=True)
    from jarvis_brain import main as start_jarvis_brain, request_shutdown as request_brain_shutdown

    register_shutdown_callback(request_brain_shutdown)

    try:
        start_jarvis_brain(prebound_sock=prebound_sock)
    except KeyboardInterrupt:
        _trigger_clean_shutdown("Terminating all JARVIS processes...")
        sys.exit(0)
    finally:
        _shutdown_event.set()
        if prebound_sock is not None:
            try:
                prebound_sock.close()
            except Exception:
                pass
        _terminate_process_tree(electron_proc)


if __name__ == "__main__":
    main()
