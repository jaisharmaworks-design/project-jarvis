import ast
import asyncio
import contextlib
import ctypes
import datetime
import gc
import glob
import json
import os
import queue
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import MagicMock, patch

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


class DummyAudioPlayer:
    def __init__(self):
        self.device = None
        self.queue = queue.Queue()
        self.stop_calls = 0
        self.flush_calls = 0
        self.start_calls = 0
        self.played_chunks = []

    def start(self):
        self.start_calls += 1

    def stop(self):
        self.stop_calls += 1
        self.flush()

    def flush(self):
        self.flush_calls += 1
        self.played_chunks.clear()
        while not self.queue.empty():
            try:
                self.queue.get_nowait()
            except queue.Empty:
                break

    def play_chunk(self, chunk):
        self.played_chunks.append(chunk)

    def queued_duration_ms(self):
        return 0.0


class DummyAudioRecorder:
    def __init__(self):
        self.device = None
        self.start_calls = 0
        self.stop_calls = 0

    def start(self):
        self.start_calls += 1

    def stop(self):
        self.stop_calls += 1

    def get_chunk(self):
        return None

    def bind_loop(self, loop, notify_event):
        pass


class TestLegacyCleanupAndHygiene(unittest.TestCase):
    """Verifies §6.2 legacy deletions, zero dead references, and zero shell=True."""

    def test_legacy_files_permanently_deleted(self):
        forbidden_paths = [
            "database.py",
            "import_leads.py",
            "leads.csv",
            "sales_agent.db",
            "sales_agent.db-shm",
            "sales_agent.db-wal",
            os.path.join("ui", "jarvis_3d.js"),
            "ui_test",
            os.path.join("core", "voice_engine.py"),
            "server.py",
        ]
        for rel in forbidden_paths:
            full = os.path.join(PROJECT_ROOT, rel)
            self.assertFalse(os.path.exists(full), f"Legacy path must be deleted: {rel}")

        # No leftover diagnostic desktop/*.log files (allow only live runtime backend.log if Electron ran)
        desktop_logs = glob.glob(os.path.join(PROJECT_ROOT, "desktop", "*.log"))
        unexpected_logs = [
            os.path.basename(p)
            for p in desktop_logs
            if os.path.basename(p).lower() not in ("backend.log", "backend.prev.log")
        ]
        self.assertEqual(unexpected_logs, [], f"Unexpected leftover desktop logs: {unexpected_logs}")

    def test_zero_legacy_references_and_no_shell_true(self):
        active_files = []
        for pattern in (
            os.path.join(PROJECT_ROOT, "jarvis.py"),
            os.path.join(PROJECT_ROOT, "jarvis_brain.py"),
            os.path.join(PROJECT_ROOT, "update_shortcut.py"),
            os.path.join(PROJECT_ROOT, "requirements.txt"),
            *glob.glob(os.path.join(PROJECT_ROOT, "core", "*.py")),
            *glob.glob(os.path.join(PROJECT_ROOT, "desktop", "*.js")),
            *glob.glob(os.path.join(PROJECT_ROOT, "ui", "*.js")),
            *glob.glob(os.path.join(PROJECT_ROOT, "ui", "*.html")),
        ):
            if os.path.isfile(pattern):
                active_files.append(pattern)

        forbidden_tokens = [
            "server.py",
            "import database",
            "from database",
            "sales_agent",
            "CloudTTS",
            "AdvancedVAD",
            "transcribe_audio_groq",
            "analyze_command_via_llm",
            "PARSER_SYSTEM_PROMPT",
            "UIBridge",
            "summarize_youtube_video",
            "jarvis_3d.js",
        ]
        for fpath in active_files:
            with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            rel = os.path.relpath(fpath, PROJECT_ROOT)
            for tok in forbidden_tokens:
                self.assertNotIn(tok, content, f"Forbidden legacy reference '{tok}' found in {rel}")
            if fpath.endswith(".py"):
                self.assertIsNone(
                    re.search(r"\bshell\s*=\s*True\b", content),
                    f"Forbidden shell=True found in {rel}",
                )

        req_path = os.path.join(PROJECT_ROOT, "requirements.txt")
        with open(req_path, "r", encoding="utf-8") as f:
            reqs = f.read().lower()
        for removed_pkg in ("edge-tts", "openwakeword", "youtube-transcript-api", "sqlmodel", "sqlalchemy", "pyautogui"):
            self.assertNotIn(removed_pkg, reqs, f"Removed dependency '{removed_pkg}' still in requirements.txt")
        for needed_pkg in ("mss", "pywin32", "comtypes"):
            self.assertIn(needed_pkg, reqs, f"Required dependency '{needed_pkg}' missing from requirements.txt")


class TestMemoryAndProductivityEngines(unittest.TestCase):
    """Tests <0.5 ms hot-cache recall, sync IDs, WAL persistence, folded tables & default-only migration."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        gc.collect()
        self.tmpdir.cleanup()

    def test_hot_cache_sub_half_ms_recall_and_sync_read_after_write(self):
        from core.memory_engine import MemoryEngine

        db_path = os.path.join(self.tmpdir.name, "hot_mem.db")
        # Long flush interval proves reads/mutations work synchronously in RAM before SQLite flush
        mem = MemoryEngine(db_path=db_path, flush_interval=60.0)
        try:
            ids = []
            for i in range(250):
                mid = mem.remember(
                    f"Fact number {i} about ARM64 vector optimization and skydive latency",
                    category="engineering",
                    key_topic=f"topic_{i}",
                    tags="arm64,perf",
                )
                ids.append(mid)
            self.assertEqual(ids, list(range(1, 251)), "Synchronous IDs must be monotonically assigned")

            # Immediate read-after-write before SQLite flush
            nid = mem.add_note("Quantum tunneling equations", title="Physics", category="study")
            tid = mem.add_task("Finish M5 suite", priority="high")
            rid, _ = mem.add_reminder("Standup check", minutes=10)

            self.assertEqual(len(mem.list_notes(query="tunneling")), 1)
            self.assertTrue(any(t["id"] == tid for t in mem.list_tasks(status="pending")))
            self.assertTrue(any(r["id"] == rid for r in mem.list_reminders(status="active")))

            self.assertTrue(mem.complete_task(tid))
            self.assertFalse(any(t["id"] == tid for t in mem.list_tasks(status="pending")))
            self.assertTrue(mem.mark_reminder_done(rid))
            self.assertFalse(any(r["id"] == rid for r in mem.list_reminders(status="active")))
            self.assertTrue(mem.delete_note(nid))
            self.assertEqual(mem.list_notes(query="tunneling"), [])

            # Benchmark hot-cache recall() latency (< 0.5 ms average / median)
            # Warm once
            hits = mem.recall(query="vector optimization", limit=5)
            self.assertGreaterEqual(len(hits), 1)

            timings_ms = []
            for _ in range(100):
                t0 = time.perf_counter()
                res = mem.recall(query="skydive latency", limit=5)
                timings_ms.append((time.perf_counter() - t0) * 1000.0)
                self.assertEqual(len(res), 5)

            timings_ms.sort()
            median_ms = timings_ms[len(timings_ms) // 2]
            avg_ms = sum(timings_ms) / len(timings_ms)
            self.assertLess(median_ms, 0.5, f"Hot-cache recall median {median_ms:.4f} ms >= 0.5 ms")
            self.assertLess(avg_ms, 0.5, f"Hot-cache recall average {avg_ms:.4f} ms >= 0.5 ms")
        finally:
            mem.close()

    def test_wal_folded_tables_and_restart_persistence(self):
        from core.memory_engine import MemoryEngine

        db_path = os.path.join(self.tmpdir.name, "persist_mem.db")
        m1 = MemoryEngine(db_path=db_path, flush_interval=0.05)
        try:
            m1.remember("Prefers dark theme and concise proofs", category="preference", key_topic="ui_style")
            m1.add_goal("Ship Skydive JARVIS", next_action="Pass Gate 1")
            nid = m1.add_note("Eigenvalues note", title="Linear Algebra", category="study")
            rid, _ = m1.add_reminder("Drink water", minutes=15)
            tid = m1.add_task("Verify WAL durability", priority="high")
            m1.flush()
        finally:
            m1.close()

        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            self.assertEqual(str(mode).lower(), "wal")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertTrue({"schema_meta", "vault_sync_state", "profiles", "memories", "goals", "decision_logs", "tasks", "reminders", "notes"}.issubset(tables))
            default_row = conn.execute("SELECT name, user_address FROM profiles WHERE name='default'").fetchone()
            self.assertIsNotNone(default_row)
            self.assertEqual(default_row[1], "Boss")

        m2 = MemoryEngine(db_path=db_path)
        try:
            self.assertEqual(len(m2.recall(query="concise proofs")), 1)
            self.assertEqual(m2.list_goals()[0]["title"], "Ship Skydive JARVIS")
            self.assertEqual(m2.list_notes(query="Eigenvalues")[0]["id"], nid)
            self.assertEqual(m2.list_reminders(status="active")[0]["id"], rid)
            self.assertEqual(m2.list_tasks(status="pending")[0]["id"], tid)
        finally:
            m2.close()

    def test_default_only_productivity_migration_isolation(self):
        import core.memory_engine as me_mod

        # 1. Explicit db_path must SKIP jarvis_productivity.db migration
        isolated_db = os.path.join(self.tmpdir.name, "isolated.db")
        m_iso = me_mod.MemoryEngine(db_path=isolated_db)
        try:
            with contextlib.closing(sqlite3.connect(isolated_db)) as conn:
                row = conn.execute("SELECT value FROM schema_meta WHERE key='migrated_productivity_db'").fetchone()
                self.assertIsNone(row, "Explicit db_path must NOT run jarvis_productivity.db migration")
        finally:
            m_iso.close()

        # 2. Default-only migration test with patched legacy/default DB paths
        legacy_prod = os.path.join(self.tmpdir.name, "legacy_prod.db")
        with contextlib.closing(sqlite3.connect(legacy_prod)) as conn:
            conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, task_name TEXT NOT NULL)")
            conn.execute("CREATE TABLE reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, reminder_text TEXT NOT NULL, remind_at TEXT NOT NULL)")
            conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL)")
            conn.execute("INSERT INTO tasks (task_name) VALUES ('Legacy migrated task')")
            conn.execute("INSERT INTO reminders (reminder_text, remind_at) VALUES ('Legacy migrated rem', '2099-01-01 12:00:00')")
            conn.execute("INSERT INTO notes (content) VALUES ('Legacy migrated note body')")
            conn.commit()

        target_default = os.path.join(self.tmpdir.name, "default_mem.db")
        with patch.object(me_mod, "_DEFAULT_DB_PATH", target_default), \
             patch.object(me_mod, "_LEGACY_PROD_DB_PATH", legacy_prod):
            m_def = me_mod.MemoryEngine(db_path=None)
            try:
                m_def.flush()
                self.assertTrue(any(t["task_name"] == "Legacy migrated task" for t in m_def.list_tasks(status="pending")))
                self.assertTrue(any(r["reminder_text"] == "Legacy migrated rem" for r in m_def.list_reminders(status="active")))
                self.assertTrue(any("Legacy migrated note body" in n["content"] for n in m_def.list_notes()))
                with contextlib.closing(sqlite3.connect(target_default)) as conn:
                    flag = conn.execute("SELECT value FROM schema_meta WHERE key='migrated_productivity_db'").fetchone()
                    self.assertEqual(flag[0], "1")
            finally:
                m_def.close()

            # Re-open default DB: idempotent (no duplicate rows inserted)
            m_def2 = me_mod.MemoryEngine(db_path=None)
            try:
                self.assertEqual(sum(1 for t in m_def2.list_tasks(status="all") if t["task_name"] == "Legacy migrated task"), 1)
            finally:
                m_def2.close()

    def test_productivity_facade_profile_sync_and_timezone(self):
        from core.productivity_engine import ProductivityEngine, productivity
        from core.memory_engine import memory

        # Default singleton ProductivityEngine delegates active_profile directly to memory singleton
        orig_prof = memory.active_profile
        try:
            productivity.set_active_profile("study")
            self.assertEqual(memory.active_profile, "study")
            self.assertEqual(productivity.active_profile, "study")
        finally:
            memory.set_active_profile(orig_prof)

        # Isolated ProductivityEngine test
        iso_db = os.path.join(self.tmpdir.name, "prod_facade.db")
        prod = ProductivityEngine(db_path=iso_db)
        try:
            prod.add_note("Default body", title="Def")
            prod.set_active_profile("study")
            self.assertEqual(prod.list_notes(), [], "Profile switch must isolate notes")
            prod.add_note("Study body", title="Math")
            self.assertEqual(len(prod.list_notes()), 1)

            past_utc = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=30)
            rid_past, _ = prod.add_reminder("Past UTC", remind_at_iso=past_utc.strftime("%Y-%m-%dT%H:%M:%SZ"))
            future_utc = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=30)
            rid_fut, _ = prod.add_reminder("Future UTC", remind_at_iso=future_utc.isoformat())
            due_ids = {r["id"] for r in prod.get_due_reminders()}
            self.assertIn(rid_past, due_ids)
            self.assertNotIn(rid_fut, due_ids)
        finally:
            prod.close()


class TestObsidianBridge(unittest.TestCase):
    """Tests ObsidianBridge layout, mtime/SHA-256 boot hydration, async atomic writes, redaction & search."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.vault_dir = os.path.join(self.tmpdir.name, "JARVIS_Vault")
        self.db_path = os.path.join(self.tmpdir.name, "obs_mem.db")

    def tearDown(self):
        gc.collect()
        self.tmpdir.cleanup()

    def test_vault_layout_async_atomic_writes_and_search(self):
        from core.memory_engine import MemoryEngine
        from core.obsidian_bridge import ObsidianBridge

        mem = MemoryEngine(db_path=self.db_path, flush_interval=0.05)
        bridge = ObsidianBridge(vault_dir=self.vault_dir, memory_engine=mem, flush_interval=0.05)
        mem.attach_obsidian_bridge(bridge)
        try:
            for sub in ("Memories", "Tasks", "Daily", "Projects", "Study Notes"):
                self.assertTrue(os.path.isdir(os.path.join(self.vault_dir, sub)), f"Missing vault subdir: {sub}")
            self.assertTrue(os.path.isfile(os.path.join(self.vault_dir, "Profile.md")))
            self.assertTrue(os.path.isfile(os.path.join(self.vault_dir, "Tasks", "Inbox.md")))

            mem.ensure_profile("default", user_address="Boss", speaking_mode="focused")
            mem.remember("Prefers minimal latency on ARM64", category="preference", key_topic="perf")
            mem.add_task("Run M5 gate", category="dev", priority="high")
            mem.add_reminder("Check telemetry", minutes=15)
            mem.add_note("Backpropagation chain rule", title="Deep Learning", category="study")
            mem.add_note("ActionExecutor architecture", title="Skydive Spec", category="project")
            bridge.append_session_summary("Completed M2 action executor checks.")
            bridge.flush()

            # Check Study Notes/ and Projects/ routing + Obsidian Markdown formatting
            study_files = glob.glob(os.path.join(self.vault_dir, "Study Notes", "*.md"))
            proj_files = glob.glob(os.path.join(self.vault_dir, "Projects", "*.md"))
            self.assertEqual(len(study_files), 1)
            self.assertEqual(len(proj_files), 1)

            with open(os.path.join(self.vault_dir, "Tasks", "Inbox.md"), "r", encoding="utf-8") as f:
                inbox_txt = f.read()
            self.assertIn("- [ ] Run M5 gate", inbox_txt)
            self.assertIn("[[Profile]]", inbox_txt)
            self.assertIn("#task", inbox_txt)

            today = datetime.date.today().isoformat()
            daily_path = os.path.join(self.vault_dir, "Daily", f"{today}.md")
            self.assertTrue(os.path.isfile(daily_path))
            with open(daily_path, "r", encoding="utf-8") as f:
                self.assertIn("Completed M2 action executor checks.", f.read())

            # Ensure no leftover atomic temp files
            leftover_tmps = [
                fn for _, _, files in os.walk(self.vault_dir) for fn in files if fn.startswith(".tmp_")
            ]
            self.assertEqual(leftover_tmps, [])

            # Search & read_vault_note + path traversal block
            hits = bridge.search_vault("Backpropagation chain rule", limit=5)
            self.assertGreaterEqual(len(hits), 1)
            self.assertIn("Deep Learning", hits[0]["title"])

            note = bridge.read_vault_note("Skydive Spec")
            self.assertTrue(note["found"])
            self.assertIn("ActionExecutor", note["content"])

            traversal = bridge.read_vault_note("../.env")
            self.assertFalse(traversal["found"])

            compact = bridge.get_compact_startup_context(max_chars=1200)
            self.assertLessEqual(len(compact), 1200)
            self.assertIn("[VAULT PROFILE]", compact)
        finally:
            bridge.close()
            mem.close()

    def test_boot_hydration_mtime_sha256_and_secret_redaction(self):
        from core.memory_engine import MemoryEngine
        from core.obsidian_bridge import ObsidianBridge, sanitize_vault_text

        os.makedirs(os.path.join(self.vault_dir, "Memories"), exist_ok=True)
        os.makedirs(os.path.join(self.vault_dir, "Tasks"), exist_ok=True)
        os.makedirs(os.path.join(self.vault_dir, "Study Notes"), exist_ok=True)

        with open(os.path.join(self.vault_dir, "Profile.md"), "w", encoding="utf-8") as f:
            f.write("---\nactive_profile: default\nuser_address: Boss\nspeaking_mode: casual\n---\n\n# JARVIS Profile\n")
        with open(os.path.join(self.vault_dir, "Memories", "Engineering.md"), "w", encoding="utf-8") as f:
            f.write("---\ntitle: Memories - Engineering\ncategory: engineering\n---\n\n- **gpu**: SwiftShader fallback enabled #profile/default\n")
        with open(os.path.join(self.vault_dir, "Tasks", "Inbox.md"), "w", encoding="utf-8") as f:
            f.write("---\ntitle: Inbox\n---\n\n## Tasks\n- [ ] Hydrated vault task #task #priority/high #profile/default\n")
        with open(os.path.join(self.vault_dir, "Study Notes", "Algorithms.md"), "w", encoding="utf-8") as f:
            f.write("---\ntitle: Algorithms\ncategory: study\nprofile: default\n---\n\n# Algorithms\n\nDijkstra shortest path\n")

        mem = MemoryEngine(db_path=self.db_path)
        bridge = ObsidianBridge(vault_dir=self.vault_dir, memory_engine=mem, flush_interval=0.05)
        try:
            res1 = bridge.hydrate_from_vault()
            self.assertGreaterEqual(res1["hydrated"], 4)
            self.assertEqual(len(mem.recall(query="SwiftShader")), 1)
            self.assertTrue(any(t["task_name"] == "Hydrated vault task" for t in mem.list_tasks(status="pending")))
            self.assertTrue(any("Dijkstra" in n["content"] for n in mem.list_notes(query="Algorithms")))

            # Second hydration with unchanged mtime/SHA-256 skips all files
            res2 = bridge.hydrate_from_vault()
            self.assertEqual(res2["hydrated"], 0)
            self.assertGreaterEqual(res2["skipped"], 4)

            # Secret & password redaction (synthetic values only)
            synthetic_g_key = "AIza" + "SyDummyTestKey1234567890ABCDEF"
            synthetic_groq = "gsk_" + "DummyTestGroqToken1234567890"
            synthetic_oai = "sk-" + "DummyOpenAIToken1234567890"
            redacted = sanitize_vault_text(
                f"k1={synthetic_g_key} k2={synthetic_groq} k3={synthetic_oai} Bearer mysecrettoken123 password=hunter2",
                extra_secrets=["SUPER_SECRET_SYNTHETIC_VALUE"],
            )
            for raw_secret in (synthetic_g_key, synthetic_groq, synthetic_oai, "mysecrettoken123", "hunter2"):
                self.assertNotIn(raw_secret, redacted)

            # Password-flagged entries must be refused before disk write, and inline secrets redacted
            self.assertFalse(bridge.sync_memory({"category": "general", "topic": "bank password", "content": "my password is secret123"}))
            self.assertFalse(bridge.append_session_summary("my password is mypassword123"))
            bridge.append_session_summary("Configured password: inline_secret_val")
            bridge.flush()
            for root_dir, _, files in os.walk(self.vault_dir):
                for fn in files:
                    if fn.endswith(".md"):
                        with open(os.path.join(root_dir, fn), "r", encoding="utf-8") as f:
                            body = f.read()
                            self.assertNotIn("secret123", body)
                            self.assertNotIn("mypassword123", body)
                            self.assertNotIn("inline_secret_val", body)
        finally:
            bridge.close()
            mem.close()


class TestScreenStreamAndCoordinates(unittest.TestCase):
    """Tests ScreenStream <= 40 ms warm capture, dirty-diff skip, ScreenShotError privacy purge & DPI math."""

    def test_coordinate_normalization_100_125_150_and_multimonitor(self):
        from core.screen_stream import norm_to_physical, norm_rect_to_physical, physical_to_norm

        # 100% / 125% / 150% physical monitor 1920x1080
        mon_primary = {"id": 1, "left": 0, "top": 0, "width": 1920, "height": 1080}
        self.assertEqual(norm_to_physical(0, 0, mon_primary), (0, 0))
        self.assertEqual(norm_to_physical(1000, 1000, mon_primary), (1919, 1079))
        self.assertEqual(norm_to_physical(-50, 1200, mon_primary), (0, 1079))

        # 125% DPI: 1920x1080 phys corresponds to 1536x864 DIP -> physical pixel (960, 540) maps back to ~500, 500
        px, py = norm_to_physical(500, 500, mon_primary)
        self.assertIn(px, (959, 960))
        self.assertIn(py, (539, 540))
        nx, ny = physical_to_norm(px, py, mon_primary)
        self.assertAlmostEqual(nx, 500.0, delta=1.0)
        self.assertAlmostEqual(ny, 500.0, delta=1.0)

        # Multi-monitor offset (secondary monitor at left=1920, top=0, 2560x1440)
        mon_second = {"id": 2, "left": 1920, "top": 0, "width": 2560, "height": 1440}
        self.assertEqual(norm_to_physical(0, 0, mon_second), (1920, 0))
        self.assertEqual(norm_to_physical(1000, 1000, mon_second), (4479, 1439))

        rect = norm_rect_to_physical(250, 100, 750, 900, mon_second)
        self.assertGreaterEqual(rect["left"], 1920)
        self.assertLessEqual(rect["right"], 4479)
        self.assertLess(rect["left"], rect["right"])
        self.assertLess(rect["top"], rect["bottom"])

    def test_warm_capture_latency_dirty_diff_and_privacy_purge(self):
        import numpy as np
        import mss.exception
        from core.screen_stream import ScreenStream

        frame_a = np.full((1080, 1920, 4), 40, dtype=np.uint8)
        frame_b = frame_a.copy()
        frame_b[100:600, 100:600, :3] = 220  # Big visual change

        class FakeShot:
            def __init__(self, arr):
                self.size = (arr.shape[1], arr.shape[0])
                self.width = arr.shape[1]
                self.height = arr.shape[0]
                self.raw = arr.tobytes()

        shot_a = FakeShot(frame_a)
        shot_b = FakeShot(frame_b)
        state = {"mode": "a"}
        statuses = []
        frames = []

        class FakeMSS:
            monitors = [
                {"left": 0, "top": 0, "width": 1920, "height": 1080},
                {"left": 0, "top": 0, "width": 1920, "height": 1080},
            ]

            def grab(self, _mon):
                if state["mode"] == "error":
                    raise mss.exception.ScreenShotError("Desktop locked")
                return shot_a if state["mode"] == "a" else shot_b

        stream = ScreenStream(
            mode="auto",
            on_frame=lambda jb, meta: frames.append((jb, meta)),
            on_status=lambda mode, st, detail: statuses.append((mode, st, detail)),
            privacy_checker=lambda: (False, ""),
        )
        sct = FakeMSS()

        # 1. Warm up PIL/numpy once, then benchmark capture + diff + 960x540 JPEG <= 40 ms
        stream._grab_and_process(sct, 1, force=True)
        state["mode"] = "b"
        t0 = time.perf_counter()
        jpg, _, skipped = stream._grab_and_process(sct, 1, force=False)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertIsNotNone(jpg)
        self.assertFalse(skipped)
        self.assertLessEqual(elapsed_ms, 40.0, f"Warm capture + diff + JPEG took {elapsed_ms:.2f} ms > 40 ms")

        # 2. Static frame dirty-diff skip
        jpg_static, _, skipped_static = stream._grab_and_process(sct, 1, force=False)
        self.assertIsNone(jpg_static)
        self.assertTrue(skipped_static)
        self.assertEqual(stream.state, "idle_skip")

        # Cached frame still exists before privacy event
        cached_jpg, _ = stream.get_latest_frame()
        self.assertIsNotNone(cached_jpg)

        # 3. ScreenShotError -> paused_privacy + immediate cached-frame purge
        state["mode"] = "error"
        jpg_err, _, _ = stream._grab_and_process(sct, 1, force=False)
        self.assertIsNone(jpg_err)
        self.assertEqual(stream.state, "paused_privacy")
        self.assertEqual(stream.get_latest_frame(), (None, 0.0), "Privacy pause must purge cached JPEG immediately")

        # 4. mode="off" also purges cached frames
        state["mode"] = "a"
        stream._grab_and_process(sct, 1, force=True)
        self.assertIsNotNone(stream.get_latest_frame()[0])
        stream.set_mode("off")
        self.assertEqual(stream.get_latest_frame(), (None, 0.0), "set_mode('off') must purge cached JPEG")
        stream.stop()

    def test_strided_downsample_color_order_and_dimensions(self):
        import io
        import numpy as np
        from PIL import Image
        from core.screen_stream import ScreenStream, TARGET_WIDTH, TARGET_HEIGHT

        # Pure red in BGRX = (0, 0, 255, 255)
        arr_1080 = np.zeros((1080, 1920, 4), dtype=np.uint8)
        arr_1080[:, :, 2] = 255  # R
        arr_1080[:, :, 3] = 255  # X

        class FakeShot:
            def __init__(self, arr):
                self.width = arr.shape[1]
                self.height = arr.shape[0]
                self.size = (self.width, self.height)
                self.raw = arr.tobytes()

        stream = ScreenStream(mode="off")
        try:
            jpg = stream._encode_jpeg(FakeShot(arr_1080), arr=arr_1080)
            with Image.open(io.BytesIO(jpg)) as im:
                self.assertEqual(im.size, (TARGET_WIDTH, TARGET_HEIGHT))
                r, g, b = im.getpixel((100, 100))
                self.assertGreater(r, 200, f"Expected red channel high, got RGB=({r},{g},{b})")
                self.assertLess(g, 40)
                self.assertLess(b, 40)

            arr_1440 = np.zeros((1440, 2560, 4), dtype=np.uint8)
            arr_1440[:, :, 1] = 255  # G
            arr_1440[:, :, 3] = 255
            jpg2 = stream._encode_jpeg(FakeShot(arr_1440), arr=arr_1440)
            with Image.open(io.BytesIO(jpg2)) as im2:
                self.assertEqual(im2.size, (TARGET_WIDTH, TARGET_HEIGHT))
                r2, g2, b2 = im2.getpixel((100, 100))
                self.assertGreater(g2, 200, f"Expected green channel high, got RGB=({r2},{g2},{b2})")
                self.assertLess(r2, 40)
                self.assertLess(b2, 40)
        finally:
            stream.stop()


class TestActionExecutorSafetyAndInput(unittest.TestCase):
    """Tests ActionExecutor NON_BLOCKING session_gen, Tier-2 gate, TOCTOU UIA, takeover & win32_input."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        gc.collect()
        self.tmpdir.cleanup()

    def test_win32_input_dpi_struct_and_protections(self):
        from core import win32_input

        if sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(win32_input.INPUT), 40)
            self.assertTrue(win32_input.ensure_dpi_aware())
            u32 = win32_input._get_user32()
            if hasattr(u32, "SetProcessDpiAwarenessContext"):
                self.assertEqual(u32.SetProcessDpiAwarenessContext.argtypes, [ctypes.c_void_p])

        for protected in ("pythonw.exe", "python.exe", "electron.exe", "explorer.exe", "lsass.exe"):
            res = win32_input.close_app(protected)
            self.assertIn("protected", res.lower(), f"Failed to protect {protected}")

        self.assertIn("blocked", win32_input.open_url("javascript:alert(1)").lower())
        self.assertIn("blocked", win32_input.open_url("file:///C:/Windows/win.ini").lower())

    def test_tier2_gate_no_llm_self_confirm_ttl_single_use_and_abort(self):
        from core.action_executor import ActionExecutor

        ui_events = []
        injected = []
        gen = {"v": 1}

        ex = ActionExecutor(
            emit_ui=lambda e: ui_events.append(e),
            on_gemini_inject=lambda txt, g: injected.append((txt, g)),
        )
        try:
            # 1. Stale session_gen dropped immediately
            stale = ex.dispatch("get_cursor_position", {}, session_gen=0, current_gen_fn=lambda: gen["v"])
            self.assertEqual(stale["status"], "stale")

            # 2. run_command ALWAYS requires Tier-2 confirmation (no keyword blacklist bypass)
            gate_cmd = ex.dispatch("run_command", {"command": "echo hello"}, session_gen=1, current_gen_fn=lambda: gen["v"])
            self.assertEqual(gate_cmd["status"], "needs_confirmation")
            self.assertEqual(gate_cmd["risk"], "tier2")
            aid = gate_cmd["action_id"]
            self.assertTrue(any(e.get("event") == "confirmation_required" and e.get("action_id") == aid for e in ui_events))

            # 3. Forbid LLM self-confirmation
            llm_try = ex.dispatch("confirm_action", {"action_id": aid, "approved": True}, session_gen=1, current_gen_fn=lambda: gen["v"])
            self.assertEqual(llm_try["status"], "error")
            self.assertIn("forbidden", llm_try["result"].lower())

            llm_src = ex.confirm_action(aid, True, source="llm")
            self.assertEqual(llm_src["status"], "rejected")

            # 4. Local UI confirmation succeeds once, then single-use blocks replay
            ok_res = ex.confirm_action(aid, True, source="user_ui")
            self.assertEqual(ok_res["status"], "ok")
            self.assertIn("hello", ok_res["result"].lower())
            self.assertTrue(any("hello" in t[0].lower() for t in injected))

            replay = ex.confirm_action(aid, True, source="user_ui")
            self.assertEqual(replay["status"], "not_found")

            # 5. delete_file outside %TEMP% requires Tier-2; inside %TEMP% executes directly
            outside_target = os.path.join(PROJECT_ROOT, "nonexistent_outside_temp.txt")
            gate_del = ex.dispatch("delete_file", {"path": outside_target}, session_gen=1, current_gen_fn=lambda: gen["v"])
            self.assertEqual(gate_del["status"], "needs_confirmation")

            temp_file = os.path.join(tempfile.gettempdir(), f"jarvis_test_tmp_{os.getpid()}.txt")
            with open(temp_file, "w", encoding="utf-8") as f:
                f.write("tmp")
            ok_del = ex.dispatch("delete_file", {"path": temp_file}, session_gen=1, current_gen_fn=lambda: gen["v"])
            self.assertEqual(ok_del["status"], "ok")
            self.assertFalse(os.path.exists(temp_file))

            # 6. TTL expiration
            gate_exp = ex.dispatch("system_power", {"action": "shutdown"}, session_gen=1, current_gen_fn=lambda: gen["v"])
            self.assertEqual(gate_exp["status"], "needs_confirmation")
            exp_id = gate_exp["action_id"]
            ex._pending_confirmations[exp_id]["expires_at"] = time.time() - 1.0
            exp_res = ex.confirm_action(exp_id, True, source="user_ui")
            self.assertEqual(exp_res["status"], "expired")

            # 7. abort_all invalidates pending confirmations & hides cursor
            cursor_cmds = []
            ex._emit_cursor = lambda c: cursor_cmds.append(c)
            gate_ab = ex.dispatch("open_website", {"url": "https://example.com/checkout"}, session_gen=1, current_gen_fn=lambda: gen["v"])
            self.assertEqual(gate_ab["status"], "needs_confirmation")
            ex.abort_all("hotkey")
            ab_res = ex.confirm_action(gate_ab["action_id"], True, source="user_hotkey")
            self.assertEqual(ab_res["status"], "not_found")
            self.assertTrue(any(c.get("cmd") == "abort" for c in cursor_cmds))
            self.assertTrue(any(c.get("cmd") == "hide" for c in cursor_cmds))
        finally:
            ex.stop()

    def test_toctou_uia_checks_vault_tools_and_mouse_takeover_suppression(self):
        from core.action_executor import ActionExecutor
        from core.memory_engine import MemoryEngine
        from core.obsidian_bridge import ObsidianBridge
        from core.uia_bridge import UNTRUSTED_UIA_MARKER
        from core import win32_input

        fake_uia = MagicMock()
        fake_uia.get_focused_element.return_value = {"is_password": True, "name": "Password"}
        fake_uia.element_from_point.return_value = {"is_password": False, "name": "Pay Now", "control_type": "Button"}
        fake_uia.get_snapshot.return_value = {"marker": UNTRUSTED_UIA_MARKER, "elements": []}

        mem = MemoryEngine(db_path=os.path.join(self.tmpdir.name, "ex_m.db"))
        vault = ObsidianBridge(vault_dir=os.path.join(self.tmpdir.name, "vault"), memory_engine=mem)
        mem.attach_obsidian_bridge(vault)
        mem.add_note("Vault search target note", title="Kernels", category="study")
        vault.flush()

        ex = ActionExecutor(uia_bridge=fake_uia, memory_engine=mem, obsidian_bridge=vault)
        try:
            # 1. TOCTOU IsPassword blocks type_text
            res_pwd = ex.dispatch("type_text", {"text": "secret"}, session_gen=1, current_gen_fn=lambda: 1)
            self.assertEqual(res_pwd["status"], "needs_confirmation")
            self.assertIn("password", res_pwd["reason"])

            # 2. TOCTOU element_from_point blocks sensitive button ("Pay Now")
            res_pay = ex.dispatch("click_point", {"x": 500, "y": 500}, session_gen=1, current_gen_fn=lambda: 1)
            self.assertEqual(res_pay["status"], "needs_confirmation")
            self.assertIn("sensitive", res_pay["reason"])

            # 3. Vault tools via ActionExecutor parallel_pool
            sv = ex.dispatch("search_vault", {"query": "Kernels"}, session_gen=1, current_gen_fn=lambda: 1)
            self.assertEqual(sv["status"], "ok")
            self.assertIn("Kernels", sv["result"])

            rv = ex.dispatch("read_vault_note", {"path_or_title": "Kernels"}, session_gen=1, current_gen_fn=lambda: 1)
            self.assertEqual(rv["status"], "ok")
            self.assertIn("Vault search target note", rv["result"])

            # 4. Mouse-takeover 80 ms SendInput suppression window
            win32_input.set_expected_cursor(500, 500, duration_s=0.080)
            with patch.object(win32_input, "get_cursor_pos", return_value=(700, 700)):
                # Inside 80 ms suppression window: >45 px deviation must NOT abort
                self.assertFalse(ex.check_mouse_takeover())

            # After suppression expires: <=45 px stays quiet, >45 px aborts
            win32_input.set_expected_cursor(500, 500, duration_s=0.0)
            time.sleep(0.01)
            with patch.object(win32_input, "get_cursor_pos", return_value=(520, 520)):
                self.assertFalse(ex.check_mouse_takeover())
            with patch.object(win32_input, "get_cursor_pos", return_value=(600, 600)):
                self.assertTrue(ex.check_mouse_takeover())
        finally:
            ex.stop()
            vault.close()
            mem.close()

    def test_invoke_element_resolves_sensitivity_before_invoke(self):
        from core.action_executor import ActionExecutor
        from core import win32_input
        from core.uia_bridge import UIABridge

        fake_uia = MagicMock()
        fake_uia.invoke_element.return_value = {
            "ok": True,
            "message": "Invoked 'Play'",
            "element": {"name": "Play", "control_type": "Button", "rect": {"center_x": 10, "center_y": 10}},
        }
        ex = ActionExecutor(uia_bridge=fake_uia)
        try:
            # 1. Substring query "now" resolving to "Pay Now" button MUST require Tier-2 confirmation
            fake_uia.find_element.return_value = {
                "name": "Pay Now",
                "control_type": "Button",
                "is_password": False,
                "window_title": "Shop",
            }
            with patch.object(win32_input, "get_foreground_window_info", return_value={"title": "Shop", "process": "chrome.exe"}):
                res_pay = ex.dispatch("invoke_element", {"name": "now"}, session_gen=1, current_gen_fn=lambda: 1)
            self.assertEqual(res_pay["status"], "needs_confirmation")
            self.assertIn("Pay Now", res_pay["summary"])
            fake_uia.invoke_element.assert_not_called()

            # 2. Substring query "now" inside "Stripe Checkout" window MUST require Tier-2 confirmation
            fake_uia.find_element.return_value = {
                "name": "Now",
                "control_type": "Button",
                "is_password": False,
                "window_title": "Stripe Checkout",
            }
            with patch.object(win32_input, "get_foreground_window_info", return_value={"title": "Stripe Checkout", "process": "chrome.exe"}):
                res_co = ex.dispatch("invoke_element", {"name": "now"}, session_gen=1, current_gen_fn=lambda: 1)
            self.assertEqual(res_co["status"], "needs_confirmation")
            self.assertIn("sensitive", res_co["reason"])
            fake_uia.invoke_element.assert_not_called()

            # 3. Resolved password field MUST require Tier-2 confirmation
            fake_uia.find_element.return_value = {
                "name": "PIN",
                "control_type": "Edit",
                "is_password": True,
                "window_title": "App",
            }
            with patch.object(win32_input, "get_foreground_window_info", return_value={"title": "App", "process": "app.exe"}):
                res_pwd = ex.dispatch("invoke_element", {"name": "pin"}, session_gen=1, current_gen_fn=lambda: 1)
            self.assertEqual(res_pwd["status"], "needs_confirmation")
            self.assertEqual(res_pwd["reason"], "toctou_is_password")
            fake_uia.invoke_element.assert_not_called()

            # 4. Partial mock where invoke_element itself flags blocked_sensitive
            fake_uia.find_element.return_value = None
            fake_uia.invoke_element.return_value = {
                "ok": False,
                "blocked_sensitive": True,
                "reason": "toctou_sensitive_target:pay",
                "element": {"name": "Pay Now", "control_type": "Button"},
            }
            with patch.object(win32_input, "get_foreground_window_info", return_value={"title": "Shop", "process": "chrome.exe"}):
                res_blk = ex.dispatch("invoke_element", {"name": "now"}, session_gen=1, current_gen_fn=lambda: 1)
            self.assertEqual(res_blk["status"], "needs_confirmation")
            self.assertIn("Pay Now", res_blk["summary"])

            # 5. Benign button succeeds cleanly
            fake_uia.find_element.return_value = {
                "name": "Play",
                "control_type": "Button",
                "is_password": False,
                "window_title": "Music",
            }
            fake_uia.invoke_element.return_value = {
                "ok": True,
                "message": "Invoked 'Play' (Button).",
                "element": {"name": "Play", "control_type": "Button", "rect": {"center_x": 10, "center_y": 10}},
            }
            with patch.object(win32_input, "get_foreground_window_info", return_value={"title": "Music", "process": "music.exe"}):
                res_ok = ex.dispatch("invoke_element", {"name": "play"}, session_gen=1, current_gen_fn=lambda: 1)
            self.assertEqual(res_ok["status"], "ok")

            # 6. UIABridge._do_invoke enforces check atomically before GetCurrentPattern
            bridge = UIABridge()
            try:
                fake_node = MagicMock()
                fake_info = {
                    "name": "Pay Now",
                    "control_type": "Button",
                    "automation_id": "",
                    "is_password": False,
                    "window_title": "Shop",
                    "process": "chrome.exe",
                }
                with patch.object(bridge, "_do_find", return_value=(fake_info, fake_node)):
                    direct_res = bridge._do_invoke(None, None, object(), "now")
                self.assertFalse(direct_res["ok"])
                self.assertTrue(direct_res.get("blocked_sensitive"))
                fake_node.GetCurrentPattern.assert_not_called()
            finally:
                bridge.stop()
        finally:
            ex.stop()

    def test_is_path_inside_temp_blocks_reparse_symlink_and_cross_drive(self):
        from core.action_executor import ActionExecutor, _is_path_inside_temp

        outside_dir = os.path.join(self.tmpdir.name, "outside_target")
        os.makedirs(outside_dir, exist_ok=True)
        secret_file = os.path.join(outside_dir, "secret.txt")
        with open(secret_file, "w", encoding="utf-8") as f:
            f.write("do not delete")

        fake_temp = os.path.join(self.tmpdir.name, "fake_temp")
        os.makedirs(fake_temp, exist_ok=True)
        reparse_path = os.path.join(fake_temp, "escape_link")
        escaped_file = os.path.join(reparse_path, "secret.txt")

        # 1. Deterministic realpath-resolution test (proves _is_path_inside_temp uses realpath, not abspath,
        #    even in restricted sandboxes that deny SeCreateSymbolicLinkPrivilege / CreateJunction).
        real_realpath = os.path.realpath

        def fake_realpath(p):
            if os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(escaped_file)):
                return real_realpath(secret_file)
            return real_realpath(p)

        with patch("tempfile.gettempdir", return_value=fake_temp), \
             patch("os.path.realpath", side_effect=fake_realpath):
            self.assertFalse(_is_path_inside_temp(escaped_file))
            # Temp root itself must be rejected
            self.assertFalse(_is_path_inside_temp(fake_temp))
            # Sibling prefix confusion must be rejected
            self.assertFalse(_is_path_inside_temp(fake_temp + "_evil\\file.txt"))
            # Different drive must safely return False (no ValueError)
            other_drive = "Z:\\outside.txt" if not fake_temp.lower().startswith("z:") else "C:\\outside.txt"
            self.assertFalse(_is_path_inside_temp(other_drive))
            # Genuine file inside fake_temp must be allowed
            legit_file = os.path.join(fake_temp, "ok.txt")
            with open(legit_file, "w", encoding="utf-8") as f:
                f.write("ok")
            self.assertTrue(_is_path_inside_temp(legit_file))

            ex = ActionExecutor()
            try:
                gate = ex.dispatch("delete_file", {"path": escaped_file}, session_gen=1, current_gen_fn=lambda: 1)
                self.assertEqual(gate["status"], "needs_confirmation")
                self.assertEqual(gate["reason"], "file_delete_outside_temp")
                self.assertTrue(os.path.exists(secret_file))
            finally:
                ex.stop()

        # 2. Best-effort real OS symlink / junction verification when host permits creating reparse points
        created_link = False
        try:
            os.symlink(outside_dir, reparse_path, target_is_directory=True)
            created_link = True
        except OSError:
            if sys.platform == "win32":
                try:
                    import _winapi
                    _winapi.CreateJunction(outside_dir, reparse_path)
                    created_link = True
                except OSError:
                    created_link = False

        if created_link:
            try:
                with patch("tempfile.gettempdir", return_value=fake_temp):
                    self.assertFalse(_is_path_inside_temp(escaped_file))
            finally:
                if os.path.lexists(reparse_path):
                    try:
                        os.rmdir(reparse_path)
                    except OSError:
                        os.unlink(reparse_path)


class FakeGeminiWS:
    """Async context manager + mock WebSocket for testing Gemini Live reconnect & tool calls."""

    def __init__(self, script):
        self.script = list(script)
        self.sent_messages = []
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self.closed = True

    async def close(self):
        self.closed = True

    async def send(self, msg):
        self.sent_messages.append(json.loads(msg))

    async def recv(self):
        while not self.closed:
            if self.script:
                item = self.script.pop(0)
                if isinstance(item, BaseException):
                    raise item
                if callable(item):
                    item = item(self)
                if item is None:
                    await asyncio.sleep(0.01)
                    continue
                return json.dumps(item) if isinstance(item, dict) else item
            await asyncio.sleep(0.02)
        raise websockets_ConnectionClosed()


def websockets_ConnectionClosed():
    from websockets.exceptions import ConnectionClosed
    return ConnectionClosed(None, None)


class TestLeanBrainAudioAndGeminiLive(unittest.TestCase):
    """Tests M3 LiveAudioPlayer <5 ms flush, gemini-live-1 wire contracts, NON_BLOCKING tools & Boss greeting."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        gc.collect()
        self.tmpdir.cleanup()

    def test_live_audio_player_fast_flush_and_missing_hw_fallback(self):
        import jarvis_brain

        with patch.object(jarvis_brain.sd, "OutputStream", side_effect=RuntimeError("no audio hw")):
            player = jarvis_brain.LiveAudioPlayer()
            player.start()
            player.play_chunk(b"\x01\x00" * 4800)  # 200 ms of 24kHz int16 mono audio
            if hasattr(player, "queued_duration_ms"):
                self.assertGreater(player.queued_duration_ms(), 0.0)

            t0 = time.perf_counter()
            if hasattr(player, "flush"):
                player.flush()
            else:
                player.stop()
            flush_ms = (time.perf_counter() - t0) * 1000.0
            self.assertLess(flush_ms, 5.0, f"LiveAudioPlayer.flush() took {flush_ms:.2f} ms >= 5 ms")
            if hasattr(player, "queued_duration_ms"):
                self.assertEqual(player.queued_duration_ms(), 0.0)
            player.stop()

    def test_gemini_live_1_wire_declarations_non_blocking(self):
        src_path = os.path.join(PROJECT_ROOT, "jarvis_brain.py")
        with open(src_path, "r", encoding="utf-8") as f:
            src = f.read()

        self.assertIn("models/gemini-4-live", src)
        self.assertIn('"MINIMAL"', src.replace("'", '"'))
        self.assertIn("NON_BLOCKING", src)
        self.assertNotIn('{"googleSearch": {}}', src)
        self.assertIn("GEMINI_LIVE_CANDIDATES", src)

        import jarvis_brain
        decls = jarvis_brain._build_tool_declarations()
        declared = []
        missing_non_blocking = []
        for decl in decls:
            name = decl.get("name")
            if isinstance(name, str) and name:
                declared.append(name)
                if decl.get("behavior") != "NON_BLOCKING":
                    missing_non_blocking.append(name)

        self.assertEqual(len(declared), len(set(declared)), f"Duplicate functionDeclarations: {declared}")
        self.assertEqual(missing_non_blocking, [], f"Tools missing behavior='NON_BLOCKING': {missing_non_blocking}")
        for expected in (
            "search_vault", "read_vault_note", "analyze_screen",
            "write_note", "read_notes", "set_reminder", "list_reminders",
            "switch_profile", "list_profiles",
        ):
            self.assertIn(expected, declared)

    def test_gemini_live_goaway_session_gen_barge_in_and_boot_greeting(self):
        import jarvis_brain
        from core.persona_engine import PersonaEngine
        from core.memory_engine import MemoryEngine
        from core.productivity_engine import ProductivityEngine

        tmp_persona = PersonaEngine(config_path=os.path.join(self.tmpdir.name, "p.json"))
        tmp_mem = MemoryEngine(db_path=os.path.join(self.tmpdir.name, "m.db"))
        tmp_prod = ProductivityEngine(db_path=os.path.join(self.tmpdir.name, "pr.db"))

        connections = []
        attempt = {"n": 0}

        def fake_connect(url, **kwargs):
            attempt["n"] += 1
            n = attempt["n"]
            if n == 1:
                ws = FakeGeminiWS([
                    {"setupComplete": {}},
                    {"sessionResumptionUpdate": {"newHandle": "handle-1", "resumable": True}},
                    {"serverContent": {"interrupted": True}},
                    {"goAway": {"timeLeft": "3s"}},
                ])
                connections.append(ws)
                return ws
            elif n == 2:
                ws = FakeGeminiWS([websockets_ConnectionClosed()])
                connections.append(ws)
                return ws
            elif n == 3:
                class FailingConnect:
                    async def __aenter__(self):
                        raise ConnectionError("Stale handle rejected")
                    async def __aexit__(self, *a):
                        pass
                return FailingConnect()
            else:
                def finish(_ws):
                    brain.current_pipeline = "idle"
                    brain.is_idle = True
                    if brain.gemini_stop_event is not None:
                        brain.gemini_stop_event.set()
                    return {"serverContent": {"turnComplete": True}}

                ws = FakeGeminiWS([{"setupComplete": {}}, finish])
                connections.append(ws)
                return ws

        brain = None
        try:
            with patch.object(jarvis_brain, "persona", tmp_persona), \
                 patch.object(jarvis_brain, "memory", tmp_mem), \
                 patch.object(jarvis_brain, "productivity", tmp_prod), \
                 patch.object(jarvis_brain.websockets, "connect", side_effect=fake_connect):

                brain = jarvis_brain.JarvisBrain()
                brain.live_player = DummyAudioPlayer()
                brain.live_recorder = DummyAudioRecorder()
                brain.send_to_ui = MagicMock(side_effect=lambda *a, **kw: asyncio.sleep(0))
                brain.send_to_ui_sync = MagicMock()
                brain.current_pipeline = "gemini_live"

                async def run_test():
                    brain.loop = asyncio.get_running_loop()
                    await asyncio.wait_for(brain.run_gemini_live(), timeout=15.0)

                asyncio.run(run_test())
        finally:
            if brain is not None and hasattr(brain, "stop_scheduler"):
                brain.stop_scheduler()
            tmp_prod.close()
            tmp_mem.close()

        self.assertGreaterEqual(len(connections), 3)
        setup0 = connections[0].sent_messages[0]["setup"]
        self.assertEqual(setup0["model"], "models/gemini-4-live")
        self.assertEqual(setup0["generationConfig"]["thinkingConfig"]["thinkingLevel"], "MINIMAL")
        self.assertEqual(setup0["sessionResumption"], {})

        # Attempt 2 used handle-1; Attempt 4 cleared stale handle after Attempt 3 failure
        self.assertEqual(connections[1].sent_messages[0]["setup"]["sessionResumption"].get("handle"), "handle-1")
        self.assertEqual(connections[2].sent_messages[0]["setup"]["sessionResumption"], {})

        # Barge-in interrupted triggered flush without stopping/tearing down stream
        self.assertGreaterEqual(brain.live_player.flush_calls, 1)

        # Startup "Boss" greeting sent once on initial boot connect, NOT on reconnect
        ws0_client = [m for m in connections[0].sent_messages if "clientContent" in m]
        self.assertEqual(len(ws0_client), 1)
        self.assertIn("Boss", ws0_client[0]["clientContent"]["turns"][0]["parts"][0]["text"])
        ws_last_client = [m for m in connections[-1].sent_messages if "clientContent" in m]
        self.assertEqual(len(ws_last_client), 0)

    def test_stale_session_gen_tool_response_dropped(self):
        import jarvis_brain

        brain = jarvis_brain.JarvisBrain()
        try:
            brain.live_player = DummyAudioPlayer()
            brain.live_recorder = DummyAudioRecorder()
            brain.send_to_ui_sync = MagicMock()
            ws = FakeGeminiWS([])
            brain._active_gemini_ws = ws
            brain._session_gen = 1

            async def run_test():
                brain.loop = asyncio.get_running_loop()

                def slow_dispatch(name, args, session_gen, current_gen_fn):
                    time.sleep(0.05)
                    return {"status": "ok", "result": "completed"}

                with patch.object(brain.action_executor, "dispatch", side_effect=slow_dispatch):
                    task = asyncio.create_task(
                        brain._run_tool_non_blocking(
                            {"id": "c-stale", "name": "get_weather", "args": {}},
                            session_gen=1,
                            gemini_ws=ws,
                        )
                    )
                    await asyncio.sleep(0.01)
                    brain._session_gen = 2  # Simulate reconnect / session bump mid-flight
                    await asyncio.wait_for(task, timeout=3.0)

            asyncio.run(run_test())
            self.assertEqual(ws.sent_messages, [], "Stale session_gen toolResponse must be dropped silently")
        finally:
            if hasattr(brain, "stop_scheduler"):
                brain.stop_scheduler()

    def test_switch_profile_sends_single_context_update(self):
        import jarvis_brain
        from core.persona_engine import PersonaEngine
        from core.memory_engine import MemoryEngine
        from core.productivity_engine import ProductivityEngine

        tmp_persona = PersonaEngine(config_path=os.path.join(self.tmpdir.name, "sp_p.json"))
        tmp_mem = MemoryEngine(db_path=os.path.join(self.tmpdir.name, "sp_m.db"))
        tmp_prod = ProductivityEngine(db_path=os.path.join(self.tmpdir.name, "sp_pr.db"))

        brain = None
        try:
            with patch.object(jarvis_brain, "persona", tmp_persona), \
                 patch.object(jarvis_brain, "memory", tmp_mem), \
                 patch.object(jarvis_brain, "productivity", tmp_prod):
                brain = jarvis_brain.JarvisBrain()
                brain.send_to_ui_sync = MagicMock()
                ws = FakeGeminiWS([])
                brain._active_gemini_ws = ws
                brain._gemini_session_established = True
                brain._session_gen = 1

                async def run_test():
                    brain._ensure_async_primitives()
                    await brain._run_tool_non_blocking(
                        {"id": "sp-1", "name": "switch_profile", "args": {"profile_name": "focus"}},
                        session_gen=1,
                        gemini_ws=ws,
                    )
                    # Allow any task scheduled via call_soon_threadsafe to run
                    await asyncio.sleep(0.05)

                asyncio.run(run_test())
                ctx_msgs = [m for m in ws.sent_messages if "contextUpdate" in m]
                tool_msgs = [m for m in ws.sent_messages if "toolResponse" in m]
                self.assertEqual(len(ctx_msgs), 1, f"Expected exactly 1 contextUpdate, got {len(ctx_msgs)}")
                self.assertEqual(len(tool_msgs), 1)
        finally:
            if brain is not None:
                if hasattr(brain, "stop_scheduler"):
                    brain.stop_scheduler()
                brain.action_executor.stop()
                brain.uia_bridge.stop()
                brain.screen_stream.stop()
            tmp_prod.close()
            tmp_mem.close()


class TestHumanCursorShapesAndScreenContext(unittest.TestCase):
    """Verifies smooth human cursor, drag/draw tools, guaranteed button release, and normalized screen/UIA context."""

    def test_human_cursor_easing_drag_shapes_and_release_on_abort(self):
        import math
        from core import win32_input

        # 1. Shape geometry
        circle_pts, closed = win32_input.generate_shape_points("circle", 500, 500, 120)
        self.assertTrue(closed)
        self.assertEqual(circle_pts[0], circle_pts[-1])
        radii = [math.hypot(x - 500, y - 500) for x, y in circle_pts]
        self.assertTrue(all(abs(r - 120.0) <= 1.5 for r in radii))
        for s in ("oval", "square", "rectangle", "triangle", "star", "heart", "line", "arrow"):
            pts, _ = win32_input.generate_shape_points(s, 400, 400, 80, 60, x2=550, y2=480)
            self.assertGreaterEqual(len(pts), 2, f"Shape {s} produced too few points")

        # 2. Smooth multi-step human glide updates expected cursor & on_step
        steps = []
        expected_calls = []
        with patch.object(win32_input, "get_cursor_pos", return_value=(100, 100)), \
             patch.object(win32_input, "_send_mouse_abs_step", side_effect=lambda x, y: (steps.append((x, y)) or (x, y))), \
             patch.object(win32_input, "move_cursor_physical", side_effect=lambda x, y: (x, y)):
            cb_pts = []
            end = win32_input.move_cursor_human(700, 500, duration_s=0.05, on_step=lambda x, y: cb_pts.append((x, y)))
        self.assertEqual(end, (700, 500))
        self.assertGreaterEqual(len(steps), 4)
        self.assertGreaterEqual(len(cb_pts), 1)

        # 3. Guaranteed mouse_up even when aborted mid-stroke
        events = []
        step_count = {"n": 0}

        def fake_step(x, y):
            step_count["n"] += 1
            return (x, y)

        def abort_mid_draw():
            return step_count["n"] >= 3

        with patch.object(win32_input, "move_cursor_human", side_effect=lambda x, y, **kw: (x, y)), \
             patch.object(win32_input, "mouse_down_physical", side_effect=lambda b="left": events.append(("down", b))), \
             patch.object(win32_input, "mouse_up_physical", side_effect=lambda b="left": events.append(("up", b))), \
             patch.object(win32_input, "_send_mouse_abs_step", side_effect=fake_step):
            win32_input.draw_path_physical(circle_pts, duration_s=0.2, closed=True, abort_fn=abort_mid_draw)
        self.assertEqual(events, [("down", "left"), ("up", "left")])

    def test_draw_shape_drag_tier2_snapshot_and_video_flush(self):
        import jarvis_brain
        from core.action_executor import ActionExecutor
        from core.uia_bridge import _attach_norm_coords, UNTRUSTED_UIA_MARKER

        decls = {d["name"]: d for d in jarvis_brain._build_tool_declarations()}
        for t in ("drag_mouse", "draw_path", "draw_shape"):
            self.assertIn(t, decls)
            self.assertEqual(decls[t].get("behavior"), "NON_BLOCKING")

        norm = _attach_norm_coords(
            {"left": 960, "top": 270, "right": 1152, "bottom": 378, "center_x": 1056, "center_y": 324},
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
        )
        self.assertEqual(norm["nx"], 550)
        self.assertEqual(norm["ny"], 300)

        fake_screen = MagicMock()
        fake_mon = {"id": 1, "left": 0, "top": 0, "width": 1920, "height": 1080}
        fake_screen.get_monitors.return_value = [fake_mon, fake_mon]
        fake_screen.capture_once.return_value = (b"FAKEJPEG", fake_mon)

        fake_uia = MagicMock()
        fake_uia.element_from_point.return_value = {"name": "Canvas", "is_password": False, "rect": {}}
        fake_uia.get_snapshot.return_value = {
            "marker": UNTRUSTED_UIA_MARKER,
            "banner": UNTRUSTED_UIA_MARKER,
            "active_window": {"title": "Untitled - Paint", "process": "mspaint.exe"},
            "canvas_hint": {"name": "Canvas", "control_type": "Custom", "nx": 500, "ny": 560},
            "controls": [{"t": "Button", "n": "Oval", "nx": 340, "ny": 95, "w": 24, "h": 24}],
            "truncated": False,
            "elapsed_ms": 12.0,
        }

        cursor_events = []
        exec_ = ActionExecutor(
            emit_ui=MagicMock(),
            emit_cursor=lambda ev: cursor_events.append(ev),
            screen_stream=fake_screen,
            uia_bridge=fake_uia,
        )
        try:
            # draw_shape auto-centers on canvas_hint and triggers post-draw burst
            with patch("core.win32_input.draw_path_physical", return_value=(960, 605)) as mock_draw:
                res = exec_.dispatch("draw_shape", {"shape": "circle", "radius_n": 100}, session_gen=1, current_gen_fn=lambda: 1)
            self.assertEqual(res["status"], "ok")
            self.assertTrue(mock_draw.called)
            self.assertTrue(mock_draw.call_args.kwargs.get("closed"))
            self.assertTrue(any("circle" in str(ev.get("text", "")).lower() for ev in cursor_events))
            fake_screen.trigger_burst.assert_called()

            # drag_mouse enforces Tier-2 gate over sensitive start control
            fake_uia.element_from_point.return_value = {"name": "Pay Now", "is_password": False, "rect": {}}
            gate = exec_.dispatch(
                "drag_mouse",
                {"start_nx": 500, "start_ny": 500, "end_nx": 700, "end_ny": 500},
                session_gen=1,
                current_gen_fn=lambda: 1,
            )
            self.assertEqual(gate["status"], "needs_confirmation")

            # get_screen_snapshot captures crisp frame & returns normalized controls + canvas_hint + cursor
            with patch("core.win32_input.get_cursor_pos", return_value=(960, 540)):
                snap_res = exec_.dispatch("get_screen_snapshot", {}, session_gen=1, current_gen_fn=lambda: 1)
            fake_screen.capture_once.assert_called_with(1, force=True, crisp=True)
            parsed = json.loads(snap_res["result"])
            self.assertEqual(parsed["controls"][0]["n"], "Oval")
            self.assertEqual(parsed["canvas_hint"]["nx"], 500)
            self.assertAlmostEqual(parsed["cursor"]["nx"], 500.261, places=2)
        finally:
            exec_.stop()

        # Verify _run_tool_non_blocking flushes queued video frame BEFORE toolResponse on get_screen_snapshot
        brain = jarvis_brain.JarvisBrain()
        try:
            brain.send_to_ui_sync = MagicMock()
            ws = FakeGeminiWS([])
            brain._active_gemini_ws = ws
            brain._session_gen = 1

            async def run_flush():
                brain._ensure_async_primitives()
                brain.screen_stream._mode = "auto"
                brain.gemini_video_queue.put_nowait((b"CRISPJPEG", fake_mon))
                with patch.object(brain.action_executor, "dispatch", return_value={"status": "ok", "result": "{}"}):
                    await brain._run_tool_non_blocking(
                        {"id": "snap-1", "name": "get_screen_snapshot", "args": {}},
                        session_gen=1,
                        gemini_ws=ws,
                    )

            asyncio.run(run_flush())
            self.assertGreaterEqual(len(ws.sent_messages), 2)
            self.assertIn("realtimeInput", ws.sent_messages[0])
            self.assertIn("video", ws.sent_messages[0]["realtimeInput"])
            self.assertIn("toolResponse", ws.sent_messages[1])
        finally:
            brain.stop_scheduler()
            brain.action_executor.stop()
            brain.uia_bridge.stop()
            brain.screen_stream.stop()

    def test_origin_guard_unit_norm_coercion_at_cursor_and_diff_honesty(self):
        import numpy as np
        from PIL import Image
        from core.action_executor import ActionExecutor, _coerce_norm_xy, _coerce_norm_size
        from core.screen_stream import annotate_coord_grid, compute_diff_metrics
        from core.uia_bridge import UIABridge, _match_score, UNTRUSTED_UIA_MARKER

        # 1. Accidental 0..1 fractional coordinates auto-scale to 0..1000 (prevents (1,1) top-left jumps)
        self.assertEqual(_coerce_norm_xy(0.5, 0.5), (500.0, 500.0, True))
        self.assertEqual(_coerce_norm_xy(0.25, 0.75), (250.0, 750.0, True))
        self.assertEqual(_coerce_norm_xy(0.0, 0.5), (0.0, 500.0, True))
        self.assertEqual(_coerce_norm_xy(500, 500), (500.0, 500.0, False))
        self.assertEqual(_coerce_norm_xy(0, 0), (0.0, 0.0, False))
        self.assertAlmostEqual(_coerce_norm_size(0.15), 150.0)
        self.assertAlmostEqual(_coerce_norm_size(150), 150.0)

        # 2. Coordinate ruler grid preserves dimensions & ROI diff detects small local strokes
        base_img = Image.new("RGB", (640, 360), (255, 255, 255))
        gridded = annotate_coord_grid(base_img)
        self.assertEqual(gridded.size, (640, 360))
        self.assertNotEqual(gridded.getpixel((320, 4)), (255, 255, 255))

        arr_a = np.full((540, 960, 3), 255, dtype=np.uint8)
        arr_b = arr_a.copy()
        same_m = compute_diff_metrics(arr_a, arr_b, roi_rect={"left": 400, "top": 200, "right": 700, "bottom": 500}, sample_stride=2)
        self.assertFalse(same_m["screen_changed"])
        # Paint a small red patch strictly inside ROI (global mean barely shifts, ROI diff jumps sharply)
        arr_b[150:180, 240:270, 0] = 0
        arr_b[150:180, 240:270, 1] = 0
        diff_m = compute_diff_metrics(arr_a, arr_b, roi_rect={"left": 400, "top": 200, "right": 700, "bottom": 500}, sample_stride=2)
        self.assertTrue(diff_m["screen_changed"])
        self.assertGreater(diff_m["roi_diff"], diff_m["global_diff"])

        # 3. _match_score prefers Button over passive ListItem & handles natural phrases ("fill tool", "red color")
        btn_oval = {"name": "Oval", "control_type": "Button", "automation_id": "", "is_offscreen": False, "rect": {"width": 25, "height": 25}}
        li_oval = {"name": "Oval", "control_type": "ListItem", "automation_id": "", "is_offscreen": False, "rect": {"width": 28, "height": 28}}
        btn_fill = {"name": "Fill", "control_type": "Button", "automation_id": "", "is_offscreen": False, "rect": {"width": 40, "height": 40}}
        li_red = {"name": "Red", "control_type": "ListItem", "automation_id": "", "is_offscreen": False, "rect": {"width": 30, "height": 30}}
        self.assertLess(_match_score("oval", btn_oval), _match_score("oval", li_oval))
        self.assertIsNotNone(_match_score("fill tool", btn_fill))
        self.assertIsNotNone(_match_score("red color", li_red))
        btn_redo = {"name": "Redo", "control_type": "Button", "automation_id": "", "is_offscreen": False, "rect": {"width": 40, "height": 40}}
        btn_open = {"name": "Open", "control_type": "Button", "automation_id": "", "is_offscreen": False, "rect": {"width": 40, "height": 40}}
        self.assertIsNone(_match_score("red color", btn_redo))
        self.assertIsNone(_match_score("pen tool", btn_open))

        # 4. Safe BFS TreeWalker fallback survives COMError on GetNextSiblingElement without discarding children
        class FakeNode:
            def __init__(self, name, ct, rect, children=()):
                self.CurrentControlType = ct
                self.CurrentName = name
                self.CurrentAutomationId = ""
                self.CurrentIsPassword = False
                self.CurrentIsEnabled = True
                self.CurrentIsKeyboardFocusable = True
                self.CurrentIsOffscreen = False
                self.CurrentBoundingRectangle = types.SimpleNamespace(**rect)
                self._children = list(children)

        leaf_a = FakeNode("Save", 50000, {"left": 10, "top": 10, "right": 50, "bottom": 50})
        leaf_b = FakeNode("Fill", 50000, {"left": 60, "top": 10, "right": 100, "bottom": 50})
        root = FakeNode("App", 50032, {"left": 0, "top": 0, "right": 800, "bottom": 600}, [leaf_a, leaf_b])

        class FailingTailWalker:
            def GetFirstChildElement(self, n):
                if n._children:
                    n._idx = 0
                    return n._children[0]
                raise OSError("E_POINTER")

            def GetNextSiblingElement(self, n):
                parent = root
                idx = parent._children.index(n)
                if idx + 1 < len(parent._children):
                    return parent._children[idx + 1]
                raise OSError("E_POINTER at end of siblings")

        bridge = UIABridge()
        try:
            items, _, _ = bridge._enumerate_nodes(None, FailingTailWalker(), root, uia_mod=None, time_budget_ms=200.0)
            names = [info["name"] for _, info in items]
            self.assertIn("Save", names)
            self.assertIn("Fill", names)
        finally:
            bridge.stop()

        # 5. ActionExecutor: at_cursor, origin guard, can_click fallback, screen_changed=false warning, locate_on_screen UIA-first
        fake_mon = {"id": 1, "left": 0, "top": 0, "width": 1920, "height": 1080}
        fake_screen = MagicMock()
        fake_screen.get_monitors.return_value = [fake_mon, fake_mon]
        fake_screen.grab_sample_frame.return_value = (arr_a, fake_mon)
        fake_screen.capture_once.return_value = (b"FAKEJPG", fake_mon)

        fake_uia = MagicMock()
        fake_uia.element_from_point.return_value = {"name": "Canvas", "is_password": False, "rect": {}}
        fake_uia.get_snapshot.return_value = {
            "marker": UNTRUSTED_UIA_MARKER,
            "canvas_hint": {"name": "Canvas", "nx": 500, "ny": 560},
            "controls": [],
        }
        fake_uia.find_all_elements.return_value = [
            {"name": "Fill", "control_type": "Button", "nx": 221, "ny": 103, "box_n": [210, 84, 231, 121], "rect": {"left": 404, "top": 91, "right": 444, "bottom": 131, "width": 40, "height": 40, "center_x": 424, "center_y": 111}}
        ]
        fake_uia.invoke_element.return_value = {
            "ok": False,
            "can_click": True,
            "message": "No pattern",
            "element": {"name": "ColorChip", "control_type": "Image", "rect": {"left": 1194, "top": 90, "right": 1224, "bottom": 120, "width": 30, "height": 30, "center_x": 1209, "center_y": 105}},
        }

        ex = ActionExecutor(screen_stream=fake_screen, uia_bridge=fake_uia)
        try:
            # at_cursor uses physical cursor directly
            with patch("core.win32_input.get_cursor_pos", return_value=(1100, 620)), \
                 patch("core.win32_input.draw_path_physical", return_value=(1100, 620)):
                res_cur = ex.dispatch("draw_shape", {"shape": "square", "at_cursor": True, "radius_n": 80}, session_gen=1, current_gen_fn=lambda: 1)
            self.assertEqual(res_cur["status"], "ok")
            self.assertIn("(1100, 620)", res_cur["result"])
            self.assertFalse(res_cur["screen_changed"])
            self.assertIn("WARNING: screen_changed=false", res_cur["result"])

            # Accidental (0, 0) center_nx/center_ny avoids top-left corner and centers on canvas_hint
            with patch("core.win32_input.draw_path_physical", return_value=(960, 604)):
                res_orig = ex.dispatch("draw_shape", {"shape": "circle", "center_nx": 0, "center_ny": 0}, session_gen=1, current_gen_fn=lambda: 1)
            self.assertIn("avoided top-left origin", res_orig["result"])
            self.assertIn("(500, 560)", res_orig["result"])

            # invoke_element smoothly clicks when can_click=True and element is benign
            fake_uia.find_element.return_value = {"name": "ColorChip", "control_type": "Image", "is_password": False, "window_title": "Paint"}
            with patch("core.win32_input.click_physical", return_value=(1209, 105)) as mock_clk:
                res_fb = ex.dispatch("invoke_element", {"name": "ColorChip"}, session_gen=1, current_gen_fn=lambda: 1)
            mock_clk.assert_called_once()
            self.assertEqual(res_fb["status"], "ok")
            self.assertIn("Clicked 'ColorChip'", res_fb["result"])

            # locate_on_screen returns UIA match immediately without calling vision REST
            loc_res = ex.dispatch("locate_on_screen", {"description": "fill tool"}, session_gen=1, current_gen_fn=lambda: 1)
            self.assertEqual(loc_res["status"], "ok")
            loc_json = json.loads(loc_res["result"])
            self.assertEqual(loc_json["source"], "uia")
            self.assertEqual(loc_json["nx"], 221)
        finally:
            ex.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
