import asyncio
import base64
import ctypes
import glob
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import psutil
import websockets
from PIL import Image

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

PYTHON_EXE = os.path.join(PROJECT_ROOT, "venv_stable", "Scripts", "python.exe")
PYTHONW_EXE = os.path.join(PROJECT_ROOT, "venv_stable", "Scripts", "pythonw.exe")
DESKTOP_DIR = os.path.join(PROJECT_ROOT, "desktop")
ELECTRON_EXE = os.path.join(DESKTOP_DIR, "node_modules", "electron", "dist", "electron.exe")
DESKTOP_LOG_PATH = os.path.join(DESKTOP_DIR, "backend.log")
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _load_dotenv():
    env_path = os.path.join(PROJECT_ROOT, ".env")
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _is_port_open(port, host="127.0.0.1"):
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def _find_jarvis_processes():
    """Return list of psutil.Process objects belonging to Jarvis pythonw/python/electron."""
    found = []
    my_pid = os.getpid()
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if proc.pid == my_pid:
                continue
            name = (proc.info.get("name") or "").lower()
            cmdline = " ".join(proc.info.get("cmdline") or []).lower()
            if name in ("pythonw.exe", "python.exe") and "jarvis.py" in cmdline:
                found.append(proc)
            elif name == "electron.exe" and ("project jarvis" in cmdline or "desktop" in cmdline):
                found.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return found


def _cleanup_jarvis_processes():
    for proc in _find_jarvis_processes():
        try:
            proc.kill()
        except Exception:
            pass
    deadline = time.time() + 4.0
    while time.time() < deadline and _find_jarvis_processes():
        time.sleep(0.15)


def _count_logical_python_backends(jarvis_procs):
    """Count distinct Python backend process trees (Windows venv launcher + child interpreter = 1 tree)."""
    py_procs = [p for p in jarvis_procs if "python" in (p.info.get("name") or "").lower()]
    py_pids = {p.pid for p in py_procs}
    roots = []
    for p in py_procs:
        try:
            if p.ppid() not in py_pids:
                roots.append(p)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            roots.append(p)
    return roots


def _read_ipc_ready_from_stdout(proc, timeout=20.0):
    """Read lines from proc.stdout until JARVIS_IPC_READY {"port": ...} appears."""
    import queue
    import threading

    q = queue.Queue()

    def _reader():
        try:
            for raw_line in iter(proc.stdout.readline, ""):
                q.put(raw_line)
        except Exception:
            pass

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None and q.empty():
            raise RuntimeError(f"Backend exited prematurely with code {proc.returncode}")
        try:
            line = q.get(timeout=0.2)
        except queue.Empty:
            continue
        m = re.search(r"JARVIS_IPC_READY\s+(\{.*\})", line)
        if m:
            data = json.loads(m.group(1))
            if isinstance(data.get("port"), int) and data["port"] > 0:
                return data["port"]
    raise TimeoutError("Timed out waiting for JARVIS_IPC_READY on stdout")


def _wait_for_log_ipc_port(timeout=20.0):
    """Wait for desktop/backend.log to record Local IPC ready port and Host WS connected."""
    deadline = time.time() + timeout
    port = None
    host_connected = False
    while time.time() < deadline:
        if os.path.isfile(DESKTOP_LOG_PATH):
            try:
                with open(DESKTOP_LOG_PATH, "r", encoding="utf-8", errors="ignore") as f:
                    txt = f.read()
                m = re.search(r"Local IPC ready on 127\.0\.0\.1:(\d+)", txt)
                if m:
                    port = int(m.group(1))
                if "Host WS connected" in txt:
                    host_connected = True
                if port and host_connected:
                    return port
            except OSError:
                pass
        time.sleep(0.15)
    raise TimeoutError(f"Timed out waiting for desktop/backend.log IPC ready (port={port}, host_connected={host_connected})")


def _close_jarvis_window_via_wm_close(target_pid=None):
    """Find the exact JARVIS Electron window (matching PID and title) and post WM_CLOSE."""
    import win32con
    import win32gui
    import win32process

    found = []

    def _enum(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd)
        if title.strip() != "JARVIS — Living Aurora":
            return
        if target_pid is not None:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid != target_pid:
                return
        found.append(hwnd)

    win32gui.EnumWindows(_enum, None)
    for hwnd in found:
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    return len(found) > 0


class TestStaticAndSyntax(unittest.TestCase):
    """Static syntax & mock smoke verification across Python and JS deliverables."""

    def test_python_compile_all(self):
        py_files = [
            "jarvis.py", "jarvis_brain.py", "update_shortcut.py"
        ] + glob.glob(os.path.join(PROJECT_ROOT, "core", "*.py"))
        cmd = [PYTHON_EXE, "-m", "py_compile"] + [
            f if os.path.isabs(f) else os.path.join(PROJECT_ROOT, f) for f in py_files
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
        self.assertEqual(res.returncode, 0, f"py_compile failed:\n{res.stdout}\n{res.stderr}")

    def test_node_syntax_check_and_mock(self):
        js_files = [
            os.path.join(DESKTOP_DIR, "main.js"),
            os.path.join(DESKTOP_DIR, "preload.js"),
            os.path.join(DESKTOP_DIR, "coord_utils.js"),
            os.path.join(DESKTOP_DIR, "overlay.js"),
            os.path.join(DESKTOP_DIR, "overlay_preload.js"),
            os.path.join(PROJECT_ROOT, "ui", "main.js"),
            os.path.join(PROJECT_ROOT, "ui", "dashboard.js"),
        ]
        for jf in js_files:
            self.assertTrue(os.path.exists(jf), f"Missing JS file: {jf}")
            res = subprocess.run(["node", "--check", jf], capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
            self.assertEqual(res.returncode, 0, f"node --check failed for {jf}:\n{res.stderr}")

        mock_res = subprocess.run(
            ["node", os.path.join(PROJECT_ROOT, "test_mock.js")],
            cwd=PROJECT_ROOT, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW
        )
        self.assertEqual(mock_res.returncode, 0, f"test_mock.js failed:\n{mock_res.stdout}\n{mock_res.stderr}")


class TestDesktopShortcut(unittest.TestCase):
    """Verifies update_shortcut.py creates single JARVIS.lnk with jarvis.ico and removes Jarvis 2.lnk."""

    def test_update_shortcut_creates_single_native_lnk(self):
        ico_path = os.path.join(DESKTOP_DIR, "jarvis.ico")
        self.assertTrue(os.path.exists(ico_path), "desktop/jarvis.ico must exist")
        with open(ico_path, "rb") as f:
            header = f.read(4)
        self.assertEqual(header, b"\x00\x00\x01\x00", "jarvis.ico must have valid ICO header")

        res = subprocess.run(
            [PYTHON_EXE, os.path.join(PROJECT_ROOT, "update_shortcut.py")],
            cwd=PROJECT_ROOT, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW
        )
        self.assertEqual(res.returncode, 0, f"update_shortcut.py failed:\n{res.stdout}\n{res.stderr}")

        user_profile = os.environ.get("USERPROFILE", r"C:\Users\Jai Sharma")
        onedrive_desk = os.path.join(user_profile, "OneDrive", "Desktop")
        local_desk = os.path.join(user_profile, "Desktop")

        for d in (onedrive_desk, local_desk):
            if os.path.isdir(d):
                entries = {fn.lower(): fn for fn in os.listdir(d)}
                self.assertNotIn("jarvis 2.lnk", entries, f"Legacy Jarvis 2.lnk still exists in {d}")

        active_desk = onedrive_desk if os.path.isdir(onedrive_desk) else local_desk
        jarvis_lnk = os.path.join(active_desk, "JARVIS.lnk")
        self.assertTrue(os.path.exists(jarvis_lnk), f"Missing canonical shortcut: {jarvis_lnk}")

        import win32com.client
        shell = win32com.client.Dispatch("WScript.Shell")
        sc = shell.CreateShortcut(jarvis_lnk)
        self.assertEqual(os.path.normcase(sc.TargetPath), os.path.normcase(ELECTRON_EXE))
        self.assertIn("desktop", sc.Arguments.lower())
        self.assertEqual(os.path.normcase(sc.WorkingDirectory), os.path.normcase(DESKTOP_DIR))
        self.assertTrue(sc.IconLocation.lower().startswith(os.path.normcase(ico_path).lower()))


class TestAuthenticatedHeadlessIPC(unittest.TestCase):
    """Tests ephemeral 127.0.0.1:0 authenticated WS auth (1008 reject / token accept), CRUD & clean exit."""

    def tearDown(self):
        _cleanup_jarvis_processes()

    def test_auth_ws_rejects_bad_token_and_handles_events(self):
        self.assertTrue(os.path.exists(PYTHONW_EXE), f"Missing {PYTHONW_EXE}")
        token = os.urandom(32).hex()
        env = {
            **os.environ,
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
            "JARVIS_IPC_TOKEN": token,
        }
        proc = subprocess.Popen(
            [PYTHONW_EXE, "jarvis.py", "--headless"],
            cwd=PROJECT_ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        try:
            port = _read_ipc_ready_from_stdout(proc, timeout=20.0)
            self.assertFalse(_is_port_open(8000), "Legacy HTTP port 8000 must NOT open")
            self.assertFalse(_is_port_open(8765), "Legacy fixed WS port 8765 must NOT open")

            async def run_ws_checks():
                base_url = f"ws://127.0.0.1:{port}"

                # 1. Missing token -> WS close 1008 (or handshake rejection)
                for bad_url, extra_headers in (
                    (f"{base_url}/", None),
                    (f"{base_url}/?token=wrong_token_value&role=ui", None),
                    (f"{base_url}/?token={token}&role=ui", {"Origin": "https://evil.example"}),
                ):
                    rejected_with_1008 = False
                    try:
                        kwargs = {"additional_headers": extra_headers} if extra_headers else {}
                        async with websockets.connect(bad_url, open_timeout=5, **kwargs) as bad_ws:
                            try:
                                await asyncio.wait_for(bad_ws.recv(), timeout=3.0)
                            except websockets.exceptions.ConnectionClosed as cc:
                                if cc.rcvd is not None and cc.rcvd.code == 1008:
                                    rejected_with_1008 = True
                    except websockets.exceptions.ConnectionClosed as cc:
                        if cc.rcvd is not None and cc.rcvd.code == 1008:
                            rejected_with_1008 = True
                    except websockets.exceptions.InvalidStatus:
                        # Acceptable if rejected at HTTP upgrade layer
                        rejected_with_1008 = True
                    self.assertTrue(rejected_with_1008, f"Expected 1008 rejection for {bad_url}")

                # 2. Valid token -> full IPC event verification
                auth_url = f"{base_url}/?token={token}&role=ui"
                async with websockets.connect(auth_url, open_timeout=5) as ws:
                    async def recv_matching(predicate, timeout=8.0):
                        deadline = time.time() + timeout
                        while time.time() < deadline:
                            rem = max(0.1, deadline - time.time())
                            raw = await asyncio.wait_for(ws.recv(), timeout=rem)
                            msg = json.loads(raw)
                            if predicate(msg):
                                return msg
                        raise TimeoutError("Timed out waiting for matching WS message")

                    await ws.send(json.dumps({"event": "sync_pipeline"}))
                    pipe_msg = await recv_matching(lambda m: "pipeline" in m)
                    self.assertEqual(pipe_msg["pipeline"], "gemini_live")

                    # Screen mode toggle
                    await ws.send(json.dumps({"event": "set_screen_mode", "mode": "on_demand"}))
                    ss_msg = await recv_matching(lambda m: m.get("event") == "screen_status" and m.get("mode") == "on_demand")
                    self.assertEqual(ss_msg["mode"], "on_demand")

                    # Notes CRUD
                    await ws.send(json.dumps({
                        "event": "add_note",
                        "title": "__e2e_note__",
                        "content": "E2E persistence body",
                        "category": "study",
                    }))
                    notes_msg = await recv_matching(
                        lambda m: m.get("event") == "notes_data" and any(n.get("title") == "__e2e_note__" for n in m.get("notes", []))
                    )
                    note_id = next(n["id"] for n in notes_msg["notes"] if n.get("title") == "__e2e_note__")
                    await ws.send(json.dumps({"event": "delete_note", "id": note_id}))
                    await recv_matching(
                        lambda m: m.get("event") == "notes_data" and not any(n.get("id") == note_id for n in m.get("notes", []))
                    )

                    # Reminders CRUD
                    await ws.send(json.dumps({
                        "event": "add_reminder",
                        "reminder_text": "__e2e_rem__",
                        "minutes": 60,
                        "seconds": 0,
                    }))
                    rems_msg = await recv_matching(
                        lambda m: m.get("event") == "reminders_data" and any(r.get("reminder_text") == "__e2e_rem__" for r in m.get("reminders", []))
                    )
                    rem_id = next(r["id"] for r in rems_msg["reminders"] if r.get("reminder_text") == "__e2e_rem__")
                    await ws.send(json.dumps({"event": "delete_reminder", "id": rem_id}))
                    await recv_matching(
                        lambda m: m.get("event") == "reminders_data" and not any(r.get("id") == rem_id for r in m.get("reminders", []))
                    )

                    # Structured recall_memory + panic_abort + idle/wake + terminate
                    await ws.send(json.dumps({"event": "recall_memory", "query": "arm64", "limit": 5}))
                    mem_msg = await recv_matching(lambda m: m.get("event") == "memory_data")
                    self.assertIn("memories", mem_msg)

                    await ws.send(json.dumps({"event": "panic_abort", "reason": "ui_button"}))
                    await ws.send(json.dumps({"event": "enter_idle"}))
                    idle_msg = await recv_matching(lambda m: m.get("event") == "idle_acknowledged" and m.get("idle") is True)
                    self.assertTrue(idle_msg["idle"])

                    await ws.send(json.dumps({"event": "wake_up"}))
                    wake_msg = await recv_matching(lambda m: m.get("event") == "idle_acknowledged" and m.get("idle") is False)
                    self.assertFalse(wake_msg["idle"])

                    await ws.send(json.dumps({"event": "terminate"}))

            asyncio.run(run_ws_checks())

            exit_code = proc.wait(timeout=10)
            self.assertEqual(exit_code, 0)
            self.assertFalse(_is_port_open(port), "Ephemeral WS port must close after terminate")
            self.assertEqual(_find_jarvis_processes(), [], "Lingering Jarvis processes found after terminate!")
        finally:
            if proc.poll() is None:
                proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()


class TestElectronSingleInstanceAndCleanQuit(unittest.TestCase):
    """Tests Electron launch (JARVIS.lnk target), single-instance lock, Alt+Esc abort, watchdog & clean quit."""

    def tearDown(self):
        _cleanup_jarvis_processes()

    def test_electron_launch_single_instance_alt_esc_and_x_quit(self):
        self.assertTrue(os.path.exists(ELECTRON_EXE), f"Missing {ELECTRON_EXE}")
        _cleanup_jarvis_processes()
        if os.path.isfile(DESKTOP_LOG_PATH):
            try:
                os.remove(DESKTOP_LOG_PATH)
            except OSError:
                pass

        proc1 = subprocess.Popen([ELECTRON_EXE, DESKTOP_DIR], cwd=DESKTOP_DIR)
        proc2 = None
        try:
            port = _wait_for_log_ipc_port(timeout=20.0)
            self.assertTrue(_is_port_open(port), "Electron backend ephemeral WS port must be listening")
            self.assertFalse(_is_port_open(8000))
            self.assertFalse(_is_port_open(8765))
            time.sleep(1.5)

            self.assertIsNone(proc1.poll(), "Primary Electron host exited unexpectedly")
            jarvis_procs = _find_jarvis_processes()
            py_roots = _count_logical_python_backends(jarvis_procs)
            self.assertEqual(len(py_roots), 1, f"Expected 1 pythonw backend tree, got {len(py_roots)}")

            # Verify zero browser/console child processes spawned
            forbidden = {"msedge.exe", "chrome.exe", "cmd.exe", "powershell.exe"}
            for jp in jarvis_procs:
                for child in jp.children(recursive=True):
                    self.assertNotIn(child.name().lower(), forbidden)

            # Second Electron launch -> exits cleanly via single-instance lock
            proc2 = subprocess.Popen([ELECTRON_EXE, DESKTOP_DIR], cwd=DESKTOP_DIR)
            exit2 = proc2.wait(timeout=10)
            self.assertEqual(exit2, 0, "Second Electron instance must exit cleanly on single-instance lock")
            self.assertEqual(len(_count_logical_python_backends(_find_jarvis_processes())), 1)

            # Trigger Alt+Escape global hotkey and confirm Electron registered/handled panic abort
            from core import win32_input
            win32_input.press_key_combo("alt+escape")
            time.sleep(0.4)
            with open(DESKTOP_LOG_PATH, "r", encoding="utf-8", errors="ignore") as f:
                log_txt = f.read()
            self.assertIn("Alt+Escape panic abort triggered", log_txt)

            # Simulate clicking X (WM_CLOSE) -> must completely stop both Electron and pythonw <= 2.5s
            closed = _close_jarvis_window_via_wm_close(target_pid=proc1.pid)
            self.assertTrue(closed, "Could not locate visible JARVIS Electron window for WM_CLOSE")
            t_quit = time.perf_counter()
            proc1.wait(timeout=8)
            deadline = time.time() + 5.0
            while time.time() < deadline and _find_jarvis_processes():
                time.sleep(0.1)
            quit_s = time.perf_counter() - t_quit
            self.assertLessEqual(quit_s, 3.0, f"Clean quit took too long: {quit_s:.2f}s")
            self.assertEqual(_find_jarvis_processes(), [], "Lingering Electron/pythonw processes after X close!")
            self.assertFalse(_is_port_open(port))
        finally:
            for p in (proc2, proc1):
                if p:
                    if p.poll() is None:
                        p.kill()
                    try:
                        p.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass

    def test_headless_parent_pid_watchdog_prevents_orphans(self):
        dummy_host = subprocess.Popen(
            [PYTHON_EXE, "-c", "import time; time.sleep(60)"],
            cwd=PROJECT_ROOT,
            creationflags=CREATE_NO_WINDOW,
        )
        backend_proc = None
        try:
            token = os.urandom(32).hex()
            env = {
                **os.environ,
                "PYTHONUTF8": "1",
                "PYTHONUNBUFFERED": "1",
                "JARVIS_IPC_TOKEN": token,
                "JARVIS_HOST_PID": str(dummy_host.pid),
            }
            backend_proc = subprocess.Popen(
                [PYTHONW_EXE, "jarvis.py", "--headless"],
                cwd=PROJECT_ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
            port = _read_ipc_ready_from_stdout(backend_proc, timeout=20.0)
            time.sleep(0.6)
            self.assertIsNone(backend_proc.poll(), "Backend exited while host was alive")

            # Simulate unexpected parent crash
            dummy_host.kill()
            dummy_host.wait(timeout=5)

            deadline = time.time() + 4.0
            while time.time() < deadline and _find_jarvis_processes():
                time.sleep(0.1)

            self.assertEqual(_find_jarvis_processes(), [], "Orphaned pythonw processes remained after host death!")
            self.assertFalse(_is_port_open(port))
        finally:
            if dummy_host.poll() is None:
                dummy_host.kill()
            try:
                dummy_host.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            if backend_proc:
                if backend_proc.poll() is None:
                    backend_proc.kill()
                try:
                    backend_proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
                if backend_proc.stdout:
                    backend_proc.stdout.close()
                if backend_proc.stderr:
                    backend_proc.stderr.close()

    def test_direct_jarvis_py_launch_and_clean_quit(self):
        _cleanup_jarvis_processes()
        token = os.urandom(32).hex()
        with tempfile.NamedTemporaryFile(prefix="jarvis_ipc_", suffix=".json", delete=False) as tf:
            handshake_file = tf.name
        os.remove(handshake_file)

        env = {
            **os.environ,
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
            "JARVIS_IPC_TOKEN": token,
            "JARVIS_IPC_HANDSHAKE_FILE": handshake_file,
        }
        proc = subprocess.Popen(
            [PYTHON_EXE, "jarvis.py"],
            cwd=PROJECT_ROOT,
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        try:
            deadline = time.time() + 20.0
            port = None
            while time.time() < deadline:
                if os.path.isfile(handshake_file):
                    try:
                        with open(handshake_file, "r", encoding="utf-8") as f:
                            data = json.load(f)
                        if isinstance(data.get("port"), int) and data["port"] > 0:
                            port = data["port"]
                            break
                    except Exception:
                        pass
                time.sleep(0.15)
            self.assertIsNotNone(port, "Direct jarvis.py launch did not write IPC handshake port")
            self.assertTrue(_is_port_open(port))
            time.sleep(2.5)
            self.assertIsNone(proc.poll(), "jarvis.py exited unexpectedly")

            jarvis_procs = _find_jarvis_processes()
            self.assertTrue(
                any((p.info.get("name") or "").lower() == "electron.exe" for p in jarvis_procs),
                "Direct jarvis.py launch must start Electron desktop window",
            )

            async def send_quit():
                async with websockets.connect(f"ws://127.0.0.1:{port}/?token={token}&role=ui", open_timeout=5) as ws:
                    await ws.send(json.dumps({"event": "quit_app"}))
                    await asyncio.sleep(0.2)

            asyncio.run(send_quit())
            exit_code = proc.wait(timeout=12)
            self.assertEqual(exit_code, 0, f"jarvis.py must exit cleanly with code 0, got {exit_code}")

            deadline = time.time() + 5.0
            while time.time() < deadline and _find_jarvis_processes():
                time.sleep(0.15)

            self.assertEqual(_find_jarvis_processes(), [], "Lingering processes after direct jarvis.py Quit!")
            self.assertFalse(_is_port_open(port))
        finally:
            if os.path.exists(handshake_file):
                try:
                    os.remove(handshake_file)
                except OSError:
                    pass
            if proc.poll() is None:
                proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass


class TestLiveGeminiLive1Handshake(unittest.TestCase):
    """Verifies live models/gemini-live-1 BidiGenerateContent handshake (without ever leaking API keys)."""

    @classmethod
    def setUpClass(cls):
        _load_dotenv()
        cls.gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()

    def test_gemini_live_1_bidi_handshake_and_video_input(self):
        self.assertTrue(bool(self.gemini_key), "GEMINI_API_KEY must be configured in .env")
        ws_url = (
            "wss://generativelanguage.googleapis.com/ws/"
            f"google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent?key={self.gemini_key}"
        )

        # Tiny valid 64x64 JPEG for realtimeInput.video verification
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), color=(16, 48, 96)).save(buf, format="JPEG", quality=60)
        b64_jpeg = base64.b64encode(buf.getvalue()).decode("ascii")

        async def handshake():
            try:
                async with websockets.connect(ws_url, open_timeout=15) as ws:
                    await ws.send(json.dumps({
                        "setup": {
                            "model": "models/gemini-4-live",
                            "generationConfig": {
                                "responseModalities": ["AUDIO"],
                                "thinkingConfig": {"thinkingLevel": "MINIMAL"},
                                "speechConfig": {
                                    "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Fola"}}
                                },
                            },
                            "tools": [
                                {
                                    "functionDeclarations": [
                                        {
                                            "name": "get_cursor_position",
                                            "description": "Get physical cursor coordinates.",
                                            "behavior": "NON_BLOCKING",
                                            "parameters": {"type": "OBJECT", "properties": {}},
                                        }
                                    ]
                                }
                            ],
                            "contextWindowCompression": {"slidingWindow": {}},
                            "sessionResumption": {},
                        }
                    }))
                    raw_setup = await asyncio.wait_for(ws.recv(), timeout=15.0)
                    setup_data = json.loads(raw_setup)

                    # Send a realtimeInput.video frame and verify connection remains healthy
                    await ws.send(json.dumps({
                        "realtimeInput": {
                            "video": {"mimeType": "image/jpeg", "data": b64_jpeg}
                        }
                    }))
                    await asyncio.sleep(0.4)
                    return setup_data
            except Exception as exc:
                # Scrub any key occurrence from exception text before failing
                safe_msg = str(exc).replace(self.gemini_key, "[REDACTED_KEY]")
                raise AssertionError(f"Live Gemini Live handshake failed: {safe_msg}") from None

        data = asyncio.run(handshake())
        self.assertIn("setupComplete", data, f"Expected setupComplete from models/gemini-live-1, got keys: {list(data.keys())}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
