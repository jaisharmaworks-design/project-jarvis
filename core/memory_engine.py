import atexit
import datetime
import os
import re
import sqlite3
import threading
import weakref

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_DEFAULT_DB_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "jarvis_memory.db"))
_LEGACY_PROD_DB_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "jarvis_productivity.db"))
_MAX_HOT_CACHE_PER_PROFILE = 500


def _tokenize(text):
    if not text:
        return set()
    return set(_TOKEN_RE.findall(str(text).lower()))


class MemoryEngine:
    def __init__(self, db_path=None, flush_interval=0.25, obsidian_bridge=None):
        self._is_default_db = db_path is None
        self.db_path = os.path.abspath(db_path) if db_path is not None else _DEFAULT_DB_PATH
        self.flush_interval = max(0.02, float(flush_interval))
        self.obsidian_bridge = obsidian_bridge

        self._lock = threading.RLock()
        self._db_lock = threading.RLock()
        self.active_profile = "default"
        self._closed = False

        self._conn = None
        self._pending_ops = []
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()

        # Synchronous ID pre-allocation & RAM hot caches
        self._next_ids = {}
        self._seq_counter = 0
        self._profiles = {}          # name -> dict
        self._mem_cache = {}         # profile -> {id: item_dict}
        self._mem_index = {}         # profile -> {token: set(ids)}
        self._mem_tokens = {}        # profile -> {id: set(tokens)}
        self._goals_cache = {}       # id -> dict
        self._notes_cache = {}       # id -> dict
        self._reminders_cache = {}   # id -> dict
        self._tasks_cache = {}       # id -> dict

        self._init_db()
        self._load_caches()

        self._writer_thread = threading.Thread(
            target=self._writer_loop, name="MemorySQLiteWriter", daemon=True
        )
        self._writer_thread.start()

        self_ref = weakref.ref(self)
        atexit.register(lambda ref=self_ref: ref() and ref().close())

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def attach_obsidian_bridge(self, bridge):
        with self._lock:
            self.obsidian_bridge = bridge

    def _normalize_profile(self, profile):
        p = (profile if profile is not None else self.active_profile) or "default"
        p = str(p).strip()
        return p or "default"

    def _table_columns(self, cursor, table_name):
        cursor.execute(f"PRAGMA table_info({table_name})")
        return {row[1] for row in cursor.fetchall()}

    def _init_db(self):
        parent = os.path.dirname(os.path.abspath(self.db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)

        with self._db_lock:
            self._conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA busy_timeout=15000;")
            cur.execute("PRAGMA cache_size=-8000;")
            cur.execute("PRAGMA temp_store=MEMORY;")

            cur.execute("""
                CREATE TABLE IF NOT EXISTS schema_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS vault_sync_state (
                    file_path TEXT PRIMARY KEY,
                    mtime_ns INTEGER,
                    sha256 TEXT,
                    updated_at TEXT
                )
            """)

            cur.execute("""
                CREATE TABLE IF NOT EXISTS profiles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL,
                    display_name TEXT,
                    user_address TEXT DEFAULT 'Boss',
                    speaking_mode TEXT DEFAULT 'casual',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute(
                "INSERT OR IGNORE INTO profiles (name, display_name, user_address, speaking_mode) "
                "VALUES ('default', 'Default', 'Boss', 'casual')"
            )

            cur.execute("""
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL,
                    key_topic TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    last_accessed TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    importance INTEGER DEFAULT 3,
                    tags TEXT,
                    profile TEXT DEFAULT 'default'
                )
            """)
            if "profile" not in self._table_columns(cur, "memories"):
                cur.execute("ALTER TABLE memories ADD COLUMN profile TEXT DEFAULT 'default'")

            cur.execute("""
                CREATE TABLE IF NOT EXISTS goals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    description TEXT,
                    status TEXT DEFAULT 'active',
                    next_action TEXT,
                    profile TEXT DEFAULT 'default',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            if "profile" not in self._table_columns(cur, "goals"):
                cur.execute("ALTER TABLE goals ADD COLUMN profile TEXT DEFAULT 'default'")

            cur.execute("""
                CREATE TABLE IF NOT EXISTS decision_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    topic TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    rationale TEXT,
                    profile TEXT DEFAULT 'default',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            if "profile" not in self._table_columns(cur, "decision_logs"):
                cur.execute("ALTER TABLE decision_logs ADD COLUMN profile TEXT DEFAULT 'default'")

            # Folded productivity tables: tasks, reminders, notes
            cur.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_name TEXT NOT NULL,
                    category TEXT DEFAULT 'general',
                    priority TEXT DEFAULT 'medium',
                    status TEXT DEFAULT 'pending',
                    due_date TEXT,
                    profile TEXT DEFAULT 'default',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            task_cols = self._table_columns(cur, "tasks")
            if "profile" not in task_cols:
                cur.execute("ALTER TABLE tasks ADD COLUMN profile TEXT DEFAULT 'default'")
            if "created_at" not in task_cols:
                cur.execute("ALTER TABLE tasks ADD COLUMN created_at TEXT")

            cur.execute("""
                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    reminder_text TEXT NOT NULL,
                    remind_at TEXT NOT NULL,
                    status TEXT DEFAULT 'active',
                    profile TEXT DEFAULT 'default',
                    created_at TEXT
                )
            """)
            rem_cols = self._table_columns(cur, "reminders")
            if "profile" not in rem_cols:
                cur.execute("ALTER TABLE reminders ADD COLUMN profile TEXT DEFAULT 'default'")
            if "created_at" not in rem_cols:
                cur.execute("ALTER TABLE reminders ADD COLUMN created_at TEXT")

            cur.execute("""
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT DEFAULT 'Note',
                    content TEXT NOT NULL,
                    category TEXT DEFAULT 'study',
                    profile TEXT DEFAULT 'default',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            note_cols = self._table_columns(cur, "notes")
            if "profile" not in note_cols:
                cur.execute("ALTER TABLE notes ADD COLUMN profile TEXT DEFAULT 'default'")
            if "created_at" not in note_cols:
                cur.execute("ALTER TABLE notes ADD COLUMN created_at TEXT")

            self._conn.commit()

            # One-time migration from legacy jarvis_productivity.db ONLY when db_path is None
            if self._is_default_db:
                self._migrate_legacy_productivity_db(cur)

            print("[MEMORY] SQLite WAL memory engine initialized.")

    def _migrate_legacy_productivity_db(self, cur):
        row = cur.execute(
            "SELECT value FROM schema_meta WHERE key = 'migrated_productivity_db'"
        ).fetchone()
        if row and row[0] == "1":
            return

        if os.path.isfile(_LEGACY_PROD_DB_PATH):
            legacy_conn = None
            try:
                legacy_conn = sqlite3.connect(_LEGACY_PROD_DB_PATH, timeout=5.0)
                lcur = legacy_conn.cursor()
                ltables = {
                    r[0]
                    for r in lcur.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }

                if "tasks" in ltables:
                    lcols = self._table_columns(lcur, "tasks")
                    sel_prof = "COALESCE(profile, 'default')" if "profile" in lcols else "'default'"
                    sel_cat = "COALESCE(category, 'general')" if "category" in lcols else "'general'"
                    sel_prio = "COALESCE(priority, 'medium')" if "priority" in lcols else "'medium'"
                    sel_stat = "COALESCE(status, 'pending')" if "status" in lcols else "'pending'"
                    sel_due = "due_date" if "due_date" in lcols else "NULL"
                    sel_ca = "created_at" if "created_at" in lcols else "CURRENT_TIMESTAMP"
                    rows = lcur.execute(
                        f"SELECT task_name, {sel_cat}, {sel_prio}, {sel_stat}, {sel_due}, {sel_prof}, {sel_ca} FROM tasks"
                    ).fetchall()
                    for r in rows:
                        exists = cur.execute(
                            "SELECT 1 FROM tasks WHERE task_name=? AND COALESCE(profile,'default')=? LIMIT 1",
                            (r[0], r[5] or "default"),
                        ).fetchone()
                        if not exists:
                            cur.execute(
                                "INSERT INTO tasks (task_name, category, priority, status, due_date, profile, created_at) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                                r,
                            )

                if "reminders" in ltables:
                    lcols = self._table_columns(lcur, "reminders")
                    sel_prof = "COALESCE(profile, 'default')" if "profile" in lcols else "'default'"
                    sel_stat = "COALESCE(status, 'active')" if "status" in lcols else "'active'"
                    sel_ca = "created_at" if "created_at" in lcols else "NULL"
                    rows = lcur.execute(
                        f"SELECT reminder_text, remind_at, {sel_stat}, {sel_prof}, {sel_ca} FROM reminders"
                    ).fetchall()
                    for r in rows:
                        exists = cur.execute(
                            "SELECT 1 FROM reminders WHERE reminder_text=? AND remind_at=? AND COALESCE(profile,'default')=? LIMIT 1",
                            (r[0], r[1], r[3] or "default"),
                        ).fetchone()
                        if not exists:
                            cur.execute(
                                "INSERT INTO reminders (reminder_text, remind_at, status, profile, created_at) "
                                "VALUES (?, ?, ?, ?, ?)",
                                r,
                            )

                if "notes" in ltables:
                    lcols = self._table_columns(lcur, "notes")
                    sel_title = "COALESCE(title, 'Note')" if "title" in lcols else "'Note'"
                    sel_cat = "COALESCE(category, 'study')" if "category" in lcols else "'study'"
                    sel_prof = "COALESCE(profile, 'default')" if "profile" in lcols else "'default'"
                    sel_ca = "created_at" if "created_at" in lcols else "CURRENT_TIMESTAMP"
                    rows = lcur.execute(
                        f"SELECT {sel_title}, content, {sel_cat}, {sel_prof}, {sel_ca} FROM notes"
                    ).fetchall()
                    for r in rows:
                        exists = cur.execute(
                            "SELECT 1 FROM notes WHERE title=? AND content=? AND COALESCE(profile,'default')=? LIMIT 1",
                            (r[0], r[1], r[3] or "default"),
                        ).fetchone()
                        if not exists:
                            cur.execute(
                                "INSERT INTO notes (title, content, category, profile, created_at) "
                                "VALUES (?, ?, ?, ?, ?)",
                                r,
                            )
            except Exception as e:
                print(f"[MEMORY] Legacy productivity migration warning: {e}")
            finally:
                if legacy_conn is not None:
                    legacy_conn.close()

        cur.execute(
            "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('migrated_productivity_db', '1')"
        )
        self._conn.commit()

    def _load_caches(self):
        with self._db_lock:
            cur = self._conn.cursor()
            with self._lock:
                for tbl in ("profiles", "memories", "goals", "decision_logs", "tasks", "reminders", "notes"):
                    max_id = cur.execute(f"SELECT COALESCE(MAX(id), 0) FROM {tbl}").fetchone()[0]
                    self._next_ids[tbl] = int(max_id) + 1

                # Profiles
                self._profiles.clear()
                for r in cur.execute(
                    "SELECT id, name, display_name, user_address, speaking_mode, created_at FROM profiles"
                ).fetchall():
                    self._profiles[r[1]] = {
                        "id": r[0],
                        "name": r[1],
                        "display_name": r[2],
                        "user_address": r[3] or "Boss",
                        "speaking_mode": r[4] or "casual",
                        "created_at": r[5],
                    }

                # Memories (keep up to _MAX_HOT_CACHE_PER_PROFILE most recent per profile)
                self._mem_cache.clear()
                self._mem_index.clear()
                self._mem_tokens.clear()
                mem_rows = cur.execute(
                    "SELECT id, category, key_topic, content, created_at, last_accessed, importance, tags, COALESCE(profile, 'default') "
                    "FROM memories ORDER BY last_accessed ASC, id ASC"
                ).fetchall()
                for r in mem_rows:
                    prof = (r[8] or "default").strip() or "default"
                    self._seq_counter += 1
                    item = {
                        "id": r[0],
                        "category": r[1],
                        "topic": r[2],
                        "content": r[3],
                        "created_at": r[4],
                        "last_accessed": r[5],
                        "importance": r[6] if r[6] is not None else 3,
                        "tags": r[7] or "",
                        "profile": prof,
                        "_seq": self._seq_counter,
                        "_haystack": f"{r[2]} {r[3]}".lower(),
                    }
                    self._insert_mem_cache_locked(prof, item)

                # Goals
                self._goals_cache.clear()
                for r in cur.execute(
                    "SELECT id, title, description, status, next_action, COALESCE(profile, 'default') FROM goals"
                ).fetchall():
                    self._goals_cache[r[0]] = {
                        "id": r[0],
                        "title": r[1],
                        "description": r[2] or "",
                        "status": r[3] or "active",
                        "next_action": r[4] or "",
                        "profile": (r[5] or "default").strip() or "default",
                    }

                # Notes
                self._notes_cache.clear()
                for r in cur.execute(
                    "SELECT id, title, content, category, COALESCE(profile, 'default'), created_at FROM notes"
                ).fetchall():
                    self._notes_cache[r[0]] = {
                        "id": r[0],
                        "title": r[1] or "Note",
                        "content": r[2],
                        "category": r[3] or "study",
                        "profile": (r[4] or "default").strip() or "default",
                        "created_at": r[5],
                    }

                # Reminders
                self._reminders_cache.clear()
                for r in cur.execute(
                    "SELECT id, reminder_text, remind_at, status, COALESCE(profile, 'default'), created_at FROM reminders"
                ).fetchall():
                    self._reminders_cache[r[0]] = {
                        "id": r[0],
                        "reminder_text": r[1],
                        "remind_at": r[2],
                        "status": r[3] or "active",
                        "profile": (r[4] or "default").strip() or "default",
                        "created_at": r[5],
                    }

                # Tasks
                self._tasks_cache.clear()
                for r in cur.execute(
                    "SELECT id, task_name, category, priority, status, due_date, COALESCE(profile, 'default'), created_at FROM tasks"
                ).fetchall():
                    self._tasks_cache[r[0]] = {
                        "id": r[0],
                        "task_name": r[1],
                        "category": r[2] or "general",
                        "priority": r[3] or "medium",
                        "status": r[4] or "pending",
                        "due_date": r[5],
                        "profile": (r[6] or "default").strip() or "default",
                        "created_at": r[7],
                    }

    def _alloc_id(self, table_name):
        nid = self._next_ids.get(table_name, 1)
        self._next_ids[table_name] = nid + 1
        return nid

    def _insert_mem_cache_locked(self, prof, item):
        pcache = self._mem_cache.setdefault(prof, {})
        pidx = self._mem_index.setdefault(prof, {})
        ptoks = self._mem_tokens.setdefault(prof, {})
        mid = item["id"]

        # Remove old tokens if updating
        if mid in ptoks:
            for tok in ptoks[mid]:
                s = pidx.get(tok)
                if s is not None:
                    s.discard(mid)
                    if not s:
                        pidx.pop(tok, None)

        pcache[mid] = item
        new_toks = _tokenize(f"{item['topic']} {item['content']} {item['tags']}")
        ptoks[mid] = new_toks
        for tok in new_toks:
            pidx.setdefault(tok, set()).add(mid)

        # Enforce RAM hot cache cap per active scope
        while len(pcache) > _MAX_HOT_CACHE_PER_PROFILE:
            oldest_id = min(pcache.keys(), key=lambda k: (pcache[k]["_seq"], k))
            self._remove_mem_cache_locked(prof, oldest_id)

    def _remove_mem_cache_locked(self, prof, mid):
        pcache = self._mem_cache.get(prof)
        if not pcache or mid not in pcache:
            return
        pcache.pop(mid, None)
        ptoks = self._mem_tokens.get(prof, {})
        pidx = self._mem_index.get(prof, {})
        old_toks = ptoks.pop(mid, ())
        for tok in old_toks:
            s = pidx.get(tok)
            if s is not None:
                s.discard(mid)
                if not s:
                    pidx.pop(tok, None)

    def _enqueue_sql(self, sql, params=()):
        with self._lock:
            if not self._closed:
                self._pending_ops.append((sql, params))
        self._wake_event.set()

    def _writer_loop(self):
        while not self._stop_event.is_set():
            self._wake_event.wait(timeout=self.flush_interval)
            self._wake_event.clear()
            self._flush_sync()

    def _flush_sync(self):
        with self._db_lock:
            if self._conn is None:
                return
            with self._lock:
                if not self._pending_ops:
                    return
                batch = self._pending_ops
                self._pending_ops = []
            try:
                cur = self._conn.cursor()
                for sql, params in batch:
                    cur.execute(sql, params)
                self._conn.commit()
            except Exception as e:
                print(f"[MEMORY] SQLite flush error: {e}")

    def flush(self, timeout=2.0):
        """Synchronously commit all pending write-behind operations to SQLite."""
        self._flush_sync()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._stop_event.set()
        self._wake_event.set()
        if hasattr(self, "_writer_thread") and self._writer_thread.is_alive():
            if threading.current_thread() is not self._writer_thread:
                self._writer_thread.join(timeout=1.5)
        with self._db_lock:
            if self._conn is not None:
                try:
                    # Drain any remaining pending ops directly before closing
                    with self._lock:
                        batch = self._pending_ops
                        self._pending_ops = []
                    if batch:
                        cur = self._conn.cursor()
                        for sql, params in batch:
                            cur.execute(sql, params)
                        self._conn.commit()
                except Exception:
                    pass
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    # ------------------------------------------------------------------
    # Vault sync state helpers (used by ObsidianBridge)
    # ------------------------------------------------------------------
    def get_vault_sync_state(self):
        with self._db_lock:
            if self._conn is None:
                return {}
            rows = self._conn.execute(
                "SELECT file_path, mtime_ns, sha256 FROM vault_sync_state"
            ).fetchall()
            return {r[0]: {"mtime_ns": r[1], "sha256": r[2]} for r in rows}

    def upsert_vault_sync_state(self, file_path, mtime_ns, sha256):
        now_str = datetime.datetime.now().isoformat(timespec="seconds")
        with self._db_lock:
            if self._conn is None:
                return
            self._conn.execute(
                "INSERT OR REPLACE INTO vault_sync_state (file_path, mtime_ns, sha256, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (file_path, int(mtime_ns), sha256, now_str),
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Profiles
    # ------------------------------------------------------------------
    def ensure_profile(self, name, display_name=None, user_address="Boss", speaking_mode="casual", _from_vault=False):
        with self._lock:
            norm_name = (str(name).strip() if name else "") or "default"
            disp = (str(display_name).strip() if display_name else "") or norm_name.title()
            addr = (str(user_address).strip() if user_address else "") or "Boss"
            mode = (str(speaking_mode).strip() if speaking_mode else "") or "casual"
            now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            existing = self._profiles.get(norm_name)
            if existing is None:
                pid = self._alloc_id("profiles")
                prof_dict = {
                    "id": pid,
                    "name": norm_name,
                    "display_name": disp,
                    "user_address": addr,
                    "speaking_mode": mode,
                    "created_at": now_str,
                }
                self._profiles[norm_name] = prof_dict
                self._enqueue_sql(
                    "INSERT OR IGNORE INTO profiles (id, name, display_name, user_address, speaking_mode, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (pid, norm_name, disp, addr, mode, now_str),
                )
            else:
                if display_name and str(display_name).strip():
                    existing["display_name"] = str(display_name).strip()
                if user_address and str(user_address).strip():
                    existing["user_address"] = str(user_address).strip()
                if speaking_mode and str(speaking_mode).strip():
                    existing["speaking_mode"] = str(speaking_mode).strip()
                prof_dict = dict(existing)
                self._enqueue_sql(
                    "UPDATE profiles SET display_name = ?, user_address = ?, speaking_mode = ? WHERE name = ?",
                    (prof_dict["display_name"], prof_dict["user_address"], prof_dict["speaking_mode"], norm_name),
                )
            snap = dict(prof_dict)

        if self.obsidian_bridge is not None and not _from_vault and norm_name == self.active_profile:
            self.obsidian_bridge.sync_profile(snap)
        return snap

    def set_active_profile(self, name):
        with self._lock:
            norm_name = (str(name).strip() if name else "") or "default"
            self.ensure_profile(norm_name)
            self.active_profile = norm_name
            snap = dict(self._profiles[norm_name])
        if self.obsidian_bridge is not None:
            self.obsidian_bridge.sync_profile(snap)
        return norm_name

    def list_profiles(self):
        with self._lock:
            items = list(self._profiles.values())
            items.sort(key=lambda p: (0 if p["name"] == "default" else 1, p["id"]))
            return [dict(p) for p in items]

    # ------------------------------------------------------------------
    # Memories (< 0.5 ms RAM hot cache + inverted token index)
    # ------------------------------------------------------------------
    def remember(self, content, category="general", key_topic="fact", importance=3, tags="", profile=None, _from_vault=False):
        """Store a fact, preference, routine, or note."""
        with self._lock:
            prof = self._normalize_profile(profile)
            now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._seq_counter += 1
            pcache = self._mem_cache.setdefault(prof, {})

            existing = None
            if key_topic and key_topic != "fact":
                for m in pcache.values():
                    if m["topic"] == key_topic and m["category"] == category:
                        existing = m
                        break

            if existing is not None:
                memory_id = existing["id"]
                existing["content"] = content
                existing["last_accessed"] = now_str
                existing["importance"] = importance
                existing["tags"] = tags or ""
                existing["_seq"] = self._seq_counter
                existing["_haystack"] = f"{key_topic} {content}".lower()
                self._insert_mem_cache_locked(prof, existing)
                self._enqueue_sql(
                    "UPDATE memories SET content = ?, last_accessed = ?, importance = ?, tags = ? WHERE id = ?",
                    (content, now_str, int(importance), tags or "", memory_id),
                )
                snap = dict(existing)
            else:
                memory_id = self._alloc_id("memories")
                item = {
                    "id": memory_id,
                    "category": category,
                    "topic": key_topic,
                    "content": content,
                    "created_at": now_str,
                    "last_accessed": now_str,
                    "importance": importance,
                    "tags": tags or "",
                    "profile": prof,
                    "_seq": self._seq_counter,
                    "_haystack": f"{key_topic} {content}".lower(),
                }
                self._insert_mem_cache_locked(prof, item)
                self._enqueue_sql(
                    "INSERT INTO memories (id, category, key_topic, content, created_at, last_accessed, importance, tags, profile) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (memory_id, category, key_topic, content, now_str, now_str, int(importance), tags or "", prof),
                )
                snap = dict(item)

        if self.obsidian_bridge is not None and not _from_vault:
            self.obsidian_bridge.sync_memory(snap)
        return memory_id

    def forget(self, topic_query, profile=None, _from_vault=False):
        """Forget facts matching a topic or query."""
        with self._lock:
            prof = self._normalize_profile(profile)
            q_lower = str(topic_query or "").lower()
            pcache = self._mem_cache.get(prof, {})
            matched_ids = [
                mid
                for mid, m in pcache.items()
                if q_lower in m["_haystack"]
            ]
            affected_cats = {pcache[mid]["category"] for mid in matched_ids}
            for mid in matched_ids:
                self._remove_mem_cache_locked(prof, mid)

            self._enqueue_sql(
                "DELETE FROM memories WHERE COALESCE(profile, 'default') = ? AND (key_topic LIKE ? OR content LIKE ?)",
                (prof, f"%{topic_query}%", f"%{topic_query}%"),
            )
            deleted_count = len(matched_ids)

        if self.obsidian_bridge is not None and not _from_vault and affected_cats:
            for cat in affected_cats:
                self.obsidian_bridge.sync_memory_category(cat)
        return deleted_count

    def recall(self, query="", category=None, limit=10, profile=None):
        """Retrieve memories by keyword matching or category in < 0.5 ms from RAM hot cache."""
        with self._lock:
            prof = self._normalize_profile(profile)
            pcache = self._mem_cache.get(prof)
            if not pcache:
                return []

            lim = max(1, int(limit))
            q = str(query or "").strip().lower()

            if not q:
                items = [
                    m for m in pcache.values()
                    if (category is None or m["category"] == category)
                ]
            else:
                tokens = _tokenize(q)
                pidx = self._mem_index.get(prof, {})
                cand_ids = None
                if tokens:
                    for tok in tokens:
                        tok_ids = pidx.get(tok)
                        if not tok_ids:
                            cand_ids = None
                            break
                        cand_ids = set(tok_ids) if cand_ids is None else (cand_ids & tok_ids)
                        if not cand_ids:
                            break

                if cand_ids:
                    candidates = (pcache[mid] for mid in cand_ids if mid in pcache)
                else:
                    # Substring fallback across bounded <= 500 RAM cache
                    candidates = pcache.values()

                items = [
                    m for m in candidates
                    if (category is None or m["category"] == category) and (q in m["_haystack"])
                ]

            items.sort(key=lambda m: (m["_seq"], m["id"]), reverse=True)
            return [
                {
                    "id": m["id"],
                    "category": m["category"],
                    "topic": m["topic"],
                    "content": m["content"],
                    "created_at": m["created_at"],
                    "profile": m["profile"],
                }
                for m in items[:lim]
            ]

    def get_memory_context_string(self, limit=15, profile=None):
        memories = self.recall(limit=limit, profile=profile)
        if not memories:
            return ""
        lines = ["[LONG-TERM MEMORY & USER CONTEXT]:"]
        for m in memories:
            lines.append(f"- [{m['category'].upper()}] {m['topic']}: {m['content']}")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Goals & Decision Logs
    # ------------------------------------------------------------------
    def add_goal(self, title, description="", next_action="", profile=None):
        with self._lock:
            prof = self._normalize_profile(profile)
            gid = self._alloc_id("goals")
            now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._goals_cache[gid] = {
                "id": gid,
                "title": title,
                "description": description or "",
                "status": "active",
                "next_action": next_action or "",
                "profile": prof,
            }
            self._enqueue_sql(
                "INSERT INTO goals (id, title, description, status, next_action, profile, created_at, updated_at) "
                "VALUES (?, ?, ?, 'active', ?, ?, ?, ?)",
                (gid, title, description or "", next_action or "", prof, now_str, now_str),
            )
        if self.obsidian_bridge is not None:
            self.obsidian_bridge.sync_profile()
        return gid

    def list_goals(self, status="active", profile=None):
        with self._lock:
            prof = self._normalize_profile(profile)
            items = [
                dict(g)
                for g in self._goals_cache.values()
                if g["status"] == status and g["profile"] == prof
            ]
            items.sort(key=lambda g: g["id"], reverse=True)
            return items

    def log_decision(self, topic, decision, rationale="", profile=None):
        with self._lock:
            prof = self._normalize_profile(profile)
            did = self._alloc_id("decision_logs")
            now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._enqueue_sql(
                "INSERT INTO decision_logs (id, topic, decision, rationale, profile, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (did, topic, decision, rationale or "", prof, now_str),
            )
            return did

    def get_user_profile(self, profile=None):
        prof = self._normalize_profile(profile)
        memories = self.recall(limit=50, profile=prof)
        goals = self.list_goals(profile=prof)
        return {
            "profile": prof,
            "preferences": [m for m in memories if m["category"] == "preference"],
            "projects": [m for m in memories if m["category"] == "project"],
            "people": [m for m in memories if m["category"] == "person"],
            "general_facts": [m for m in memories if m["category"] == "general"],
            "active_goals": goals,
        }

    # ------------------------------------------------------------------
    # Folded Notes, Reminders & Tasks (Synchronous IDs + RAM Read-After-Write)
    # ------------------------------------------------------------------
    def add_note(self, content, title="Note", category="study", profile=None, _from_vault=False):
        with self._lock:
            prof = self._normalize_profile(profile)
            title = (title or "Note").strip() or "Note"
            category = (category or "study").strip() or "study"
            nid = self._alloc_id("notes")
            now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            item = {
                "id": nid,
                "title": title,
                "content": content,
                "category": category,
                "profile": prof,
                "created_at": now_str,
            }
            self._notes_cache[nid] = item
            self._enqueue_sql(
                "INSERT INTO notes (id, title, content, category, profile, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (nid, title, content, category, prof, now_str),
            )
            snap = dict(item)
        if self.obsidian_bridge is not None and not _from_vault:
            self.obsidian_bridge.sync_note(snap)
        return nid

    def list_notes(self, query="", limit=20, profile=None):
        with self._lock:
            prof = self._normalize_profile(profile)
            q = str(query or "").strip().lower()
            lim = max(1, int(limit))
            items = []
            for n in self._notes_cache.values():
                if n["profile"] != prof:
                    continue
                if q and (q not in n["title"].lower() and q not in n["content"].lower()):
                    continue
                items.append(dict(n))
            items.sort(key=lambda n: n["id"], reverse=True)
            return items[:lim]

    def delete_note(self, note_id, profile=None, _from_vault=False):
        with self._lock:
            nid = int(note_id)
            existing = self._notes_cache.get(nid)
            if existing is None:
                return False
            if profile is not None:
                prof = self._normalize_profile(profile)
                if existing["profile"] != prof:
                    return False
                self._enqueue_sql(
                    "DELETE FROM notes WHERE id = ? AND COALESCE(profile, 'default') = ?",
                    (nid, prof),
                )
            else:
                self._enqueue_sql("DELETE FROM notes WHERE id = ?", (nid,))
            removed = self._notes_cache.pop(nid)
        if self.obsidian_bridge is not None and not _from_vault:
            self.obsidian_bridge.sync_note(removed, deleted=True)
        return True

    def add_reminder(self, reminder_text, minutes=None, seconds=None, remind_at_iso=None, profile=None, _from_vault=False):
        if remind_at_iso:
            iso_str = str(remind_at_iso).strip()
            if iso_str.endswith("Z"):
                iso_str = iso_str[:-1] + "+00:00"
            target = datetime.datetime.fromisoformat(iso_str)
            if target.tzinfo is not None:
                target = target.astimezone().replace(tzinfo=None)
        else:
            delta_s = (float(minutes or 0) * 60.0) + float(seconds or 0)
            if delta_s <= 0:
                delta_s = 60.0
            target = datetime.datetime.now() + datetime.timedelta(seconds=delta_s)
        target_str = target.strftime("%Y-%m-%d %H:%M:%S")
        created_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        with self._lock:
            prof = self._normalize_profile(profile)
            rid = self._alloc_id("reminders")
            item = {
                "id": rid,
                "reminder_text": reminder_text,
                "remind_at": target_str,
                "status": "active",
                "profile": prof,
                "created_at": created_str,
            }
            self._reminders_cache[rid] = item
            self._enqueue_sql(
                "INSERT INTO reminders (id, reminder_text, remind_at, status, profile, created_at) "
                "VALUES (?, ?, ?, 'active', ?, ?)",
                (rid, reminder_text, target_str, prof, created_str),
            )
            snap = dict(item)
        if self.obsidian_bridge is not None and not _from_vault:
            self.obsidian_bridge.sync_reminder(snap)
        return rid, target_str

    def get_due_reminders(self):
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            items = [
                dict(r)
                for r in self._reminders_cache.values()
                if r["status"] == "active" and r["remind_at"] <= now_str
            ]
            items.sort(key=lambda r: r["remind_at"])
            return items

    def mark_reminder_done(self, reminder_id, _from_vault=False):
        with self._lock:
            rid = int(reminder_id)
            item = self._reminders_cache.get(rid)
            if item is None:
                return False
            item["status"] = "done"
            self._enqueue_sql("UPDATE reminders SET status = 'done' WHERE id = ?", (rid,))
            snap = dict(item)
        if self.obsidian_bridge is not None and not _from_vault:
            self.obsidian_bridge.sync_reminder(snap)
        return True

    def delete_reminder(self, reminder_id, _from_vault=False):
        with self._lock:
            rid = int(reminder_id)
            if rid not in self._reminders_cache:
                return False
            self._reminders_cache.pop(rid, None)
            self._enqueue_sql("DELETE FROM reminders WHERE id = ?", (rid,))
        if self.obsidian_bridge is not None and not _from_vault:
            self.obsidian_bridge.sync_reminder()
        return True

    def list_reminders(self, status="active", profile=None):
        with self._lock:
            prof = self._normalize_profile(profile)
            items = [
                dict(r)
                for r in self._reminders_cache.values()
                if r["profile"] == prof and (status in (None, "all") or r["status"] == status)
            ]
            items.sort(key=lambda r: r["remind_at"])
            return items

    def add_task(self, task_name, category="general", priority="medium", due_date=None, profile=None, _from_vault=False):
        with self._lock:
            prof = self._normalize_profile(profile)
            tid = self._alloc_id("tasks")
            now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            item = {
                "id": tid,
                "task_name": task_name,
                "category": category or "general",
                "priority": priority or "medium",
                "status": "pending",
                "due_date": due_date,
                "profile": prof,
                "created_at": now_str,
            }
            self._tasks_cache[tid] = item
            self._enqueue_sql(
                "INSERT INTO tasks (id, task_name, category, priority, status, due_date, profile, created_at) "
                "VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)",
                (tid, task_name, item["category"], item["priority"], due_date, prof, now_str),
            )
            snap = dict(item)
        if self.obsidian_bridge is not None and not _from_vault:
            self.obsidian_bridge.sync_task(snap)
        return tid

    def list_tasks(self, status="pending", profile=None):
        with self._lock:
            prof = self._normalize_profile(profile)
            items = [
                dict(t)
                for t in self._tasks_cache.values()
                if t["profile"] == prof and (status in (None, "all") or t["status"] == status)
            ]
            items.sort(key=lambda t: t["id"], reverse=True)
            return items

    def complete_task(self, task_id, _from_vault=False):
        with self._lock:
            tid = int(task_id)
            item = self._tasks_cache.get(tid)
            if item is None:
                return False
            item["status"] = "completed"
            self._enqueue_sql("UPDATE tasks SET status = 'completed' WHERE id = ?", (tid,))
            snap = dict(item)
        if self.obsidian_bridge is not None and not _from_vault:
            self.obsidian_bridge.sync_task(snap)
        return True


# Global Singleton Instances
memory = MemoryEngine()
try:
    from core.obsidian_bridge import ObsidianBridge
    obsidian_bridge = ObsidianBridge(memory_engine=memory)
    memory.attach_obsidian_bridge(obsidian_bridge)
except Exception as _obs_err:
    obsidian_bridge = None
    print(f"[MEMORY] ObsidianBridge initialization warning: {_obs_err}")
