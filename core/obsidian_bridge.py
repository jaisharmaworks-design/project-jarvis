import atexit
import datetime
import hashlib
import json
import os
import re
import tempfile
import threading
import weakref

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_DEFAULT_VAULT_DIR = os.path.join(_PROJECT_ROOT, "JARVIS_Vault")

_SECRET_ENV_KEY_RE = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD|PASS|AUTH)", re.IGNORECASE)

_SECRET_PATTERNS = [
    (re.compile(r"AIza[0-9A-Za-z_\-]{20,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"gsk_[0-9A-Za-z_\-]{16,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"sk-[0-9A-Za-z_\-]{16,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"ghp_[0-9A-Za-z]{20,}"), "[REDACTED_TOKEN]"),
    (re.compile(r"xox[baprs]-[0-9A-Za-z\-]{10,}"), "[REDACTED_TOKEN]"),
    (re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), "Bearer [REDACTED_TOKEN]"),
    (
        re.compile(
            r"(?i)([a-z0-9_-]*(?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|password|passwd)|secret|token|pwd)"
            r"(\s*[:=]\s*)([\"']?)([^\s\"'`\n]{3,})(\3)"
        ),
        r"\1\2[REDACTED]",
    ),
]

_PASSWORD_FLAG_RE = re.compile(
    r"(?i)(?:password|passwd|passcode|credential|pin[\s_]*code|secret[\s_]*key|api[\s_]*key|private[\s_]*key|master[\s_]*key)"
)


def _load_env_secret_values(env_path=None):
    """Load secret values from .env and os.environ solely in memory for redaction."""
    secrets = set()
    for k, v in os.environ.items():
        if v and len(v.strip()) >= 8 and _SECRET_ENV_KEY_RE.search(k):
            secrets.add(v.strip())

    path = env_path or os.path.join(_PROJECT_ROOT, ".env")
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if v and len(v) >= 8 and _SECRET_ENV_KEY_RE.search(k):
                        secrets.add(v)
        except Exception:
            pass
    return sorted(secrets, key=len, reverse=True)


def sanitize_vault_text(text, extra_secrets=None):
    """Redact API keys, tokens, passwords, and .env secrets before any disk write."""
    if text is None:
        return ""
    cleaned = str(text)
    if not cleaned:
        return ""

    secrets = _load_env_secret_values()
    if extra_secrets:
        secrets = sorted(set(secrets).union(s for s in extra_secrets if s and len(s) >= 6), key=len, reverse=True)

    for secret in secrets:
        if secret in cleaned:
            cleaned = cleaned.replace(secret, "[REDACTED_SECRET]")

    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)

    return cleaned


def is_password_flagged(text="", topic="", category=""):
    """Return True if an entry appears to store a password, PIN, or secret credential."""
    combined = f"{category} {topic} {text}".strip()
    if not combined:
        return False
    if _PASSWORD_FLAG_RE.search(f"{category} {topic}"):
        return True
    if re.search(r"(?i)\b(my\s+password\s+is|password\s*[:=]|passcode\s*[:=]|pin\s+is)\b", str(text)):
        return True
    return False


def _slugify(name, default="note"):
    s = re.sub(r"[^A-Za-z0-9 _\-]+", "", str(name or "")).strip()
    s = re.sub(r"\s+", " ", s)
    return (s[:80] or default).strip()


def _parse_frontmatter(raw_text):
    """Parse minimal YAML frontmatter and return (dict, body)."""
    if not raw_text.startswith("---"):
        return {}, raw_text
    lines = raw_text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, raw_text

    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        return {}, raw_text

    fm = {}
    current_list_key = None
    for line in lines[1:end_idx]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key:
            fm.setdefault(current_list_key, []).append(stripped[2:].strip().strip('"').strip("'"))
            continue
        current_list_key = None
        if ":" in line:
            k, v = line.split(":", 1)
            k = k.strip()
            v = v.strip()
            if not v:
                fm[k] = []
                current_list_key = k
            elif v.startswith("[") and v.endswith("]"):
                inner = v[1:-1].strip()
                fm[k] = [item.strip().strip('"').strip("'") for item in inner.split(",") if item.strip()]
            else:
                fm[k] = v.strip('"').strip("'")

    body = "\n".join(lines[end_idx + 1 :]).lstrip("\n")
    return fm, body


def _format_frontmatter(meta):
    lines = ["---"]
    for k, v in meta.items():
        if isinstance(v, list):
            lines.append(f"{k}:")
            for item in v:
                lines.append(f"  - {item}")
        elif isinstance(v, bool):
            lines.append(f"{k}: {'true' if v else 'false'}")
        elif isinstance(v, (int, float)):
            lines.append(f"{k}: {v}")
        else:
            safe_val = str(v if v is not None else "").replace("\n", " ").replace('"', '\\"')
            lines.append(f'{k}: "{safe_val}"')
    lines.append("---")
    return "\n".join(lines)


def _file_stats(path):
    st = os.stat(path)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return st.st_mtime_ns, h.hexdigest()


class ObsidianBridge:
    """Plain-Markdown Obsidian-compatible vault bridge with async write-behind & boot hydration."""

    SUBDIRS = ("Memories", "Tasks", "Daily", "Projects", "Study Notes")

    def __init__(self, vault_dir=None, memory_engine=None, flush_interval=0.5):
        self._is_default_vault = vault_dir is None
        self.vault_dir = os.path.abspath(vault_dir or _DEFAULT_VAULT_DIR)
        self.memory_engine = memory_engine
        self.flush_interval = max(0.05, float(flush_interval))

        self._lock = threading.RLock()
        self._drain_lock = threading.Lock()
        self._io_lock = threading.Lock()
        self._pending_jobs = {}  # key -> callable or payload
        self._pending_order = []
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._closed = False

        self._sidecar_state_path = os.path.join(self.vault_dir, ".vault_sync_state.json")
        self._extra_secrets = _load_env_secret_values()

        self._ensure_vault_layout()

        self._writer_thread = threading.Thread(
            target=self._writer_loop, name="ObsidianVaultWriter", daemon=True
        )
        self._writer_thread.start()

        self_ref = weakref.ref(self)
        atexit.register(lambda ref=self_ref: ref() and ref().close())

        if self._is_default_vault and self.memory_engine is not None:
            self.hydrate_from_vault()

    def attach_memory_engine(self, memory_engine, hydrate=False):
        with self._lock:
            self.memory_engine = memory_engine
        if hydrate:
            self.hydrate_from_vault()

    def _ensure_vault_layout(self):
        os.makedirs(self.vault_dir, exist_ok=True)
        for sub in self.SUBDIRS:
            os.makedirs(os.path.join(self.vault_dir, sub), exist_ok=True)

        profile_path = os.path.join(self.vault_dir, "Profile.md")
        if not os.path.exists(profile_path):
            content = self._render_profile_markdown({
                "name": "default",
                "display_name": "Default",
                "user_address": "Boss",
                "speaking_mode": "casual",
            })
            self._atomic_write_file(profile_path, content, record_state=False)

        inbox_path = os.path.join(self.vault_dir, "Tasks", "Inbox.md")
        if not os.path.exists(inbox_path):
            content = self._render_inbox_markdown([], [])
            self._atomic_write_file(inbox_path, content, record_state=False)

    def _sanitize(self, text):
        return sanitize_vault_text(text, extra_secrets=self._extra_secrets)

    def _load_sync_state(self):
        if self.memory_engine is not None and hasattr(self.memory_engine, "get_vault_sync_state"):
            try:
                return self.memory_engine.get_vault_sync_state()
            except Exception:
                pass
        if os.path.isfile(self._sidecar_state_path):
            try:
                with open(self._sidecar_state_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception:
                pass
        return {}

    def _save_sync_state_entry(self, rel_path, mtime_ns, sha256):
        rel_norm = rel_path.replace("\\", "/")
        if self.memory_engine is not None and hasattr(self.memory_engine, "upsert_vault_sync_state"):
            try:
                self.memory_engine.upsert_vault_sync_state(rel_norm, mtime_ns, sha256)
                return
            except Exception:
                pass
        state = self._load_sync_state()
        state[rel_norm] = {"mtime_ns": mtime_ns, "sha256": sha256}
        try:
            self._atomic_write_raw(self._sidecar_state_path, json.dumps(state, indent=2))
        except Exception:
            pass

    def _atomic_write_raw(self, target_path, content):
        parent = os.path.dirname(os.path.abspath(target_path))
        os.makedirs(parent, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".md", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, target_path)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass
            raise

    def _atomic_write_file(self, target_path, content, record_state=True):
        safe_content = self._sanitize(content)
        with self._io_lock:
            self._atomic_write_raw(target_path, safe_content)
            if record_state:
                mtime_ns, sha256 = _file_stats(target_path)
                rel_path = os.path.relpath(target_path, self.vault_dir)
                self._save_sync_state_entry(rel_path, mtime_ns, sha256)

    def _enqueue_job(self, job_key, fn):
        with self._lock:
            if self._closed:
                return
            if job_key not in self._pending_jobs:
                self._pending_order.append(job_key)
            self._pending_jobs[job_key] = fn
        self._wake_event.set()

    def _writer_loop(self):
        while not self._stop_event.is_set():
            self._wake_event.wait(timeout=self.flush_interval)
            self._wake_event.clear()
            self._drain_once()

    def _drain_once(self):
        with self._drain_lock:
            while True:
                with self._lock:
                    if not self._pending_order:
                        return
                    key = self._pending_order.pop(0)
                    fn = self._pending_jobs.pop(key, None)
                if fn is not None:
                    try:
                        fn()
                    except Exception as e:
                        print(f"[OBSIDIAN] Background sync error ({key}): {e}")

    def flush(self, timeout=2.0):
        """Synchronously flush all queued vault writes."""
        self._drain_once()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._stop_event.set()
        self._wake_event.set()
        if self._writer_thread.is_alive() and threading.current_thread() is not self._writer_thread:
            self._writer_thread.join(timeout=1.5)
        self._drain_once()

    # ------------------------------------------------------------------
    # Rendering helpers (Obsidian Flavored Markdown)
    # ------------------------------------------------------------------
    def _render_profile_markdown(self, profile_dict, goals=None):
        prof_name = self._sanitize(profile_dict.get("name", "default"))
        disp = self._sanitize(profile_dict.get("display_name", prof_name.title()))
        addr = self._sanitize(profile_dict.get("user_address", "Boss"))
        mode = self._sanitize(profile_dict.get("speaking_mode", "casual"))
        today = datetime.date.today().isoformat()

        fm = _format_frontmatter({
            "title": "JARVIS Profile",
            "active_profile": prof_name,
            "display_name": disp,
            "user_address": addr,
            "speaking_mode": mode,
            "updated": today,
            "tags": ["jarvis", "profile", f"profile/{prof_name}"],
        })
        lines = [
            fm,
            "",
            "# JARVIS Profile",
            "",
            f"- **Active Profile:** `{prof_name}` ({disp})",
            f"- **User Address:** {addr}",
            f"- **Speaking Mode:** {mode}",
            "",
            "## Quick Links",
            f"- [[Daily/{today}|Today's Daily Note]]",
            "- [[Tasks/Inbox|Task & Reminder Inbox]]",
            "- [[Memories/General|General Memories]]",
        ]
        if goals:
            lines.extend(["", "## Active Goals"])
            for g in goals[:10]:
                g_title = self._sanitize(g.get("title", ""))
                next_act = self._sanitize(g.get("next_action", ""))
                suffix = f" — Next: {next_act}" if next_act else ""
                lines.append(f"- [ ] {g_title}{suffix}")
        lines.append("")
        return "\n".join(lines)

    def _render_inbox_markdown(self, tasks, reminders):
        today = datetime.date.today().isoformat()
        fm = _format_frontmatter({
            "title": "Tasks & Reminders Inbox",
            "updated": today,
            "tags": ["jarvis", "tasks", "reminders"],
        })
        lines = [fm, "", "# Tasks & Reminders Inbox", "", f"Linked: [[Profile]] · [[Daily/{today}]]", "", "## Tasks"]
        if not tasks:
            lines.append("<!-- No tasks yet -->")
        for t in tasks:
            tid = t.get("id", "")
            done = str(t.get("status", "pending")).lower() == "completed"
            box = "x" if done else " "
            name = self._sanitize(t.get("task_name", ""))
            cat = self._sanitize(t.get("category", "general"))
            prio = self._sanitize(t.get("priority", "medium"))
            prof = self._sanitize(t.get("profile", "default"))
            due = f" (due {self._sanitize(t['due_date'])})" if t.get("due_date") else ""
            lines.append(f"- [{box}] {name}{due} #task #priority/{prio} #category/{cat} #profile/{prof} ^task-{tid}")

        lines.extend(["", "## Reminders"])
        if not reminders:
            lines.append("<!-- No reminders yet -->")
        for r in reminders:
            rid = r.get("id", "")
            done = str(r.get("status", "active")).lower() == "done"
            box = "x" if done else " "
            text = self._sanitize(r.get("reminder_text", ""))
            at = self._sanitize(r.get("remind_at", ""))
            prof = self._sanitize(r.get("profile", "default"))
            lines.append(f"- [{box}] {text} (@{at}) #reminder #profile/{prof} ^rem-{rid}")

        lines.append("")
        return "\n".join(lines)

    def _render_memories_category_markdown(self, category, memories):
        safe_cat = _slugify(category, "general").lower()
        title = f"Memories - {safe_cat.title()}"
        fm = _format_frontmatter({
            "title": title,
            "category": safe_cat,
            "updated": datetime.date.today().isoformat(),
            "tags": ["jarvis", "memory", f"memory/{safe_cat}"],
        })
        lines = [fm, "", f"# {title}", "", "Linked: [[Profile]]", ""]
        for m in memories:
            mid = m.get("id", "")
            topic = self._sanitize(m.get("topic", m.get("key_topic", "fact")))
            content = self._sanitize(m.get("content", ""))
            prof = self._sanitize(m.get("profile", "default"))
            raw_tags = str(m.get("tags") or "").strip()
            tag_str = " ".join(f"#{_slugify(t, 'tag').replace(' ', '-')}" for t in raw_tags.split(",") if t.strip())
            tag_suffix = f" {tag_str}" if tag_str else ""
            lines.append(f"- **{topic}**: {content} #profile/{prof}{tag_suffix} ^mem-{mid}")
        lines.append("")
        return "\n".join(lines)

    def _render_note_markdown(self, note):
        nid = note.get("id", "")
        title = self._sanitize(note.get("title", "Note"))
        category = self._sanitize(note.get("category", "study"))
        prof = self._sanitize(note.get("profile", "default"))
        content = self._sanitize(note.get("content", ""))
        today = datetime.date.today().isoformat()
        fm = _format_frontmatter({
            "title": title,
            "note_id": nid,
            "category": category,
            "profile": prof,
            "created_at": str(note.get("created_at") or today),
            "tags": ["jarvis", "note", f"category/{_slugify(category, 'study').lower()}", f"profile/{prof}"],
        })
        lines = [fm, "", f"# {title}", "", f"Linked: [[Profile]] · [[Daily/{today}]]", "", content, ""]
        return "\n".join(lines)

    def _note_target_path(self, note):
        cat = str(note.get("category", "study")).lower()
        folder = "Projects" if any(k in cat for k in ("project", "work", "code", "dev")) else "Study Notes"
        title_slug = _slugify(note.get("title", "Note"), "Note")
        nid = note.get("id", "")
        filename = f"{title_slug} ({nid}).md" if nid else f"{title_slug}.md"
        return os.path.join(self.vault_dir, folder, filename)

    # ------------------------------------------------------------------
    # Public Async Write-Behind Sync Methods
    # ------------------------------------------------------------------
    def sync_profile(self, profile_dict=None, goals=None):
        if profile_dict is None and self.memory_engine is not None:
            profs = self.memory_engine.list_profiles()
            active = self.memory_engine.active_profile
            profile_dict = next((p for p in profs if p["name"] == active), {"name": active, "user_address": "Boss", "speaking_mode": "casual"})
        if profile_dict is None:
            return
        if goals is None and self.memory_engine is not None:
            goals = self.memory_engine.list_goals(profile=profile_dict.get("name"))
        snap_profile = dict(profile_dict)
        snap_goals = list(goals or [])

        def _write():
            path = os.path.join(self.vault_dir, "Profile.md")
            self._atomic_write_file(path, self._render_profile_markdown(snap_profile, snap_goals))

        self._enqueue_job("profile", _write)

    def sync_memory(self, memory_item):
        if not isinstance(memory_item, dict):
            return False
        content = str(memory_item.get("content", ""))
        topic = str(memory_item.get("topic", memory_item.get("key_topic", "fact")))
        category = str(memory_item.get("category", "general"))
        if is_password_flagged(content, topic=topic, category=category):
            return False

        cat_slug = _slugify(category, "general").lower()

        def _write():
            if self.memory_engine is not None:
                # Snapshot all non-password memories in this category across profiles
                mems = []
                for prof in self.memory_engine.list_profiles():
                    for m in self.memory_engine.recall(category=category, limit=500, profile=prof["name"]):
                        if not is_password_flagged(m.get("content", ""), m.get("topic", ""), m.get("category", "")):
                            mems.append(m)
            else:
                mems = [memory_item]
            path = os.path.join(self.vault_dir, "Memories", f"{cat_slug.title()}.md")
            self._atomic_write_file(path, self._render_memories_category_markdown(cat_slug, mems))

        self._enqueue_job(f"memory:{cat_slug}", _write)
        return True

    def sync_memory_category(self, category="general"):
        cat_slug = _slugify(category, "general").lower()

        def _write():
            mems = []
            if self.memory_engine is not None:
                for prof in self.memory_engine.list_profiles():
                    for m in self.memory_engine.recall(category=category, limit=500, profile=prof["name"]):
                        if not is_password_flagged(m.get("content", ""), m.get("topic", ""), m.get("category", "")):
                            mems.append(m)
            path = os.path.join(self.vault_dir, "Memories", f"{cat_slug.title()}.md")
            self._atomic_write_file(path, self._render_memories_category_markdown(cat_slug, mems))

        self._enqueue_job(f"memory:{cat_slug}", _write)
        return True

    def sync_task(self, task_item=None):
        if task_item and is_password_flagged(task_item.get("task_name", ""), category=task_item.get("category", "")):
            return False
        self._enqueue_inbox_refresh(extra_task=task_item)
        return True

    def sync_reminder(self, reminder_item=None):
        if reminder_item and is_password_flagged(reminder_item.get("reminder_text", "")):
            return False
        self._enqueue_inbox_refresh(extra_reminder=reminder_item)
        return True

    def _enqueue_inbox_refresh(self, extra_task=None, extra_reminder=None):
        def _write():
            if self.memory_engine is not None:
                tasks = []
                reminders = []
                for prof in self.memory_engine.list_profiles():
                    pname = prof["name"]
                    tasks.extend(self.memory_engine.list_tasks(status="all", profile=pname))
                    reminders.extend(self.memory_engine.list_reminders(status="all", profile=pname))
                tasks.sort(key=lambda x: x.get("id", 0), reverse=True)
                reminders.sort(key=lambda x: x.get("remind_at", ""))
            else:
                tasks = [extra_task] if extra_task else []
                reminders = [extra_reminder] if extra_reminder else []
            path = os.path.join(self.vault_dir, "Tasks", "Inbox.md")
            self._atomic_write_file(path, self._render_inbox_markdown(tasks, reminders))

        self._enqueue_job("inbox", _write)

    def sync_note(self, note_item, deleted=False):
        if not isinstance(note_item, dict):
            return False
        if not deleted and is_password_flagged(
            note_item.get("content", ""), topic=note_item.get("title", ""), category=note_item.get("category", "")
        ):
            return False
        snap = dict(note_item)

        def _write():
            path = self._note_target_path(snap)
            if deleted:
                with self._io_lock:
                    if os.path.exists(path):
                        os.remove(path)
                return
            self._atomic_write_file(path, self._render_note_markdown(snap))

        self._enqueue_job(f"note:{snap.get('id', snap.get('title', 'note'))}", _write)
        return True

    def append_session_summary(self, summary_text, date_str=None, profile="default"):
        if not summary_text or is_password_flagged(summary_text):
            return False
        safe_summary = self._sanitize(summary_text).strip().replace("\n", " ")
        if not safe_summary:
            return False
        day = date_str or datetime.date.today().isoformat()
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        prof = self._sanitize(profile or "default")

        def _write():
            daily_path = os.path.join(self.vault_dir, "Daily", f"{day}.md")
            if os.path.isfile(daily_path):
                with open(daily_path, "r", encoding="utf-8", errors="ignore") as f:
                    existing = f.read()
            else:
                fm = _format_frontmatter({
                    "title": f"Daily Log {day}",
                    "date": day,
                    "tags": ["jarvis", "daily"],
                })
                existing = f"{fm}\n\n# Daily Log {day}\n\nLinked: [[Profile]] · [[Tasks/Inbox]]\n\n## Session History\n"

            if "## Session History" not in existing:
                existing = existing.rstrip() + "\n\n## Session History\n"

            entry = f"- `{timestamp}` (#profile/{prof}): {safe_summary}\n"
            updated = existing.rstrip("\n") + "\n" + entry
            self._atomic_write_file(daily_path, updated)

        self._enqueue_job(f"daily:{day}", _write)
        return True

    # ------------------------------------------------------------------
    # Boot Hydration (mtime_ns + sha256)
    # ------------------------------------------------------------------
    def hydrate_from_vault(self):
        """Scan vault .md files and hydrate any modified files into MemoryEngine."""
        if self.memory_engine is None:
            return {"hydrated": 0, "skipped": 0}

        state = self._load_sync_state()
        hydrated = 0
        skipped = 0

        for root, _, files in os.walk(self.vault_dir):
            for fname in sorted(files):
                if not fname.endswith(".md"):
                    continue
                full_path = os.path.join(root, fname)
                rel_path = os.path.relpath(full_path, self.vault_dir).replace("\\", "/")
                try:
                    mtime_ns, sha256 = _file_stats(full_path)
                except OSError:
                    continue

                prev = state.get(rel_path)
                if prev and prev.get("mtime_ns") == mtime_ns and prev.get("sha256") == sha256:
                    skipped += 1
                    continue
                if prev and prev.get("sha256") == sha256:
                    self._save_sync_state_entry(rel_path, mtime_ns, sha256)
                    skipped += 1
                    continue

                try:
                    with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
                        raw = f.read()
                    self._hydrate_single_file(rel_path, raw)
                    self._save_sync_state_entry(rel_path, mtime_ns, sha256)
                    hydrated += 1
                except Exception as e:
                    print(f"[OBSIDIAN] Hydration error for {rel_path}: {e}")

        return {"hydrated": hydrated, "skipped": skipped}

    def _hydrate_single_file(self, rel_path, raw_text):
        fm, body = _parse_frontmatter(raw_text)
        mem = self.memory_engine
        if mem is None:
            return

        if rel_path == "Profile.md":
            prof_name = str(fm.get("active_profile") or "default").strip() or "default"
            addr = str(fm.get("user_address") or "Boss").strip() or "Boss"
            mode = str(fm.get("speaking_mode") or "casual").strip() or "casual"
            disp = str(fm.get("display_name") or prof_name.title()).strip()
            mem.ensure_profile(prof_name, display_name=disp, user_address=addr, speaking_mode=mode, _from_vault=True)
            return

        if rel_path.startswith("Memories/"):
            default_cat = str(fm.get("category") or os.path.splitext(os.path.basename(rel_path))[0]).lower()
            found_bullets = False
            for line in body.splitlines():
                s = line.strip()
                if not s.startswith("- "):
                    continue
                found_bullets = True
                item_text = s[2:].strip()
                item_text = re.sub(r"\s+\^mem-\d+\s*$", "", item_text)
                prof_match = re.search(r"#profile/([A-Za-z0-9_\-]+)", item_text)
                prof = prof_match.group(1) if prof_match else str(fm.get("profile") or "default")
                item_text_clean = re.sub(r"\s*#profile/[A-Za-z0-9_\-]+", "", item_text).strip()

                topic = "fact"
                content = item_text_clean
                m_bold = re.match(r"^\*\*(.+?)\*\*:\s*(.+)$", item_text_clean)
                if m_bold:
                    topic = m_bold.group(1).strip()
                    content = m_bold.group(2).strip()
                elif ":" in item_text_clean:
                    t, c = item_text_clean.split(":", 1)
                    if len(t.strip()) <= 40:
                        topic = t.strip()
                        content = c.strip()

                if content and not is_password_flagged(content, topic, default_cat):
                    mem.remember(content, category=default_cat, key_topic=topic, profile=prof, _from_vault=True)

            if not found_bullets and body.strip():
                title = str(fm.get("title") or os.path.splitext(os.path.basename(rel_path))[0]).strip()
                clean_body = body.strip()
                if not is_password_flagged(clean_body, title, default_cat):
                    mem.remember(clean_body, category=default_cat, key_topic=title, profile=str(fm.get("profile") or "default"), _from_vault=True)
            return

        if rel_path == "Tasks/Inbox.md" or rel_path.startswith("Daily/"):
            section = "tasks"
            existing_tasks = {}
            for prof in mem.list_profiles():
                for t in mem.list_tasks(status="all", profile=prof["name"]):
                    existing_tasks[(prof["name"], t["task_name"].strip().lower())] = t

            for line in body.splitlines():
                s = line.strip()
                if s.lower().startswith("## reminders"):
                    section = "reminders"
                    continue
                elif s.lower().startswith("## tasks"):
                    section = "tasks"
                    continue
                elif s.startswith("## "):
                    section = "other"
                    continue

                m_chk = re.match(r"^- \[( |x|X)\]\s+(.+)$", s)
                if not m_chk:
                    continue
                is_done = m_chk.group(1).lower() == "x"
                text = m_chk.group(2).strip()
                prof_match = re.search(r"#profile/([A-Za-z0-9_\-]+)", text)
                prof = prof_match.group(1) if prof_match else "default"

                if section == "reminders":
                    rem_id_m = re.search(r"\^rem-(\d+)", text)
                    if is_done and rem_id_m:
                        mem.mark_reminder_done(int(rem_id_m.group(1)), _from_vault=True)
                    continue

                # Task line
                task_id_m = re.search(r"\^task-(\d+)", text)
                prio_m = re.search(r"#priority/([A-Za-z0-9_\-]+)", text)
                cat_m = re.search(r"#category/([A-Za-z0-9_\-]+)", text)
                prio = prio_m.group(1) if prio_m else "medium"
                cat = cat_m.group(1) if cat_m else "general"

                clean_task = re.sub(r"\^task-\d+", "", text)
                clean_task = re.sub(r"#(?:task|priority/\S+|category/\S+|profile/\S+)", "", clean_task)
                clean_task = re.sub(r"\(due\s+[^)]+\)", "", clean_task).strip()
                if not clean_task or is_password_flagged(clean_task):
                    continue

                if task_id_m and is_done:
                    mem.complete_task(int(task_id_m.group(1)), _from_vault=True)
                elif (prof, clean_task.lower()) not in existing_tasks:
                    tid = mem.add_task(clean_task, category=cat, priority=prio, profile=prof, _from_vault=True)
                    if is_done:
                        mem.complete_task(tid, _from_vault=True)
            return

        if rel_path.startswith("Projects/") or rel_path.startswith("Study Notes/"):
            title = str(fm.get("title") or os.path.splitext(os.path.basename(rel_path))[0]).strip()
            cat = str(fm.get("category") or ("project" if rel_path.startswith("Projects/") else "study")).strip()
            prof = str(fm.get("profile") or "default").strip()
            # Strip leading H1 and "Linked:" line if generated
            body_lines = body.splitlines()
            cleaned_lines = []
            for idx, ln in enumerate(body_lines):
                if idx == 0 and ln.startswith("# "):
                    continue
                if idx <= 2 and ln.startswith("Linked: [["):
                    continue
                cleaned_lines.append(ln)
            content = "\n".join(cleaned_lines).strip()
            if content and not is_password_flagged(content, title, cat):
                existing_notes = mem.list_notes(query=title, limit=50, profile=prof)
                if not any(n["title"].strip().lower() == title.lower() and n["content"].strip() == content for n in existing_notes):
                    mem.add_note(content, title=title, category=cat, profile=prof, _from_vault=True)

    # ------------------------------------------------------------------
    # Search, Read & Compact Startup Context
    # ------------------------------------------------------------------
    def _iter_vault_markdown_files(self):
        results = []
        for root, _, files in os.walk(self.vault_dir):
            for fname in files:
                if fname.endswith(".md"):
                    full_path = os.path.join(root, fname)
                    rel_path = os.path.relpath(full_path, self.vault_dir).replace("\\", "/")
                    results.append((rel_path, full_path))
        results.sort(key=lambda item: item[0])
        return results

    def search_vault(self, query, limit=5):
        """Search all Markdown files in JARVIS_Vault for deep historical recall."""
        q = str(query or "").strip().lower()
        lim = max(1, int(limit or 5))
        tokens = [t for t in re.findall(r"[a-z0-9_]+", q) if len(t) >= 2]
        hits = []

        for rel_path, full_path in self._iter_vault_markdown_files():
            try:
                with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
                    raw = f.read()
            except OSError:
                continue

            fm, body = _parse_frontmatter(raw)
            title = str(fm.get("title") or os.path.splitext(os.path.basename(rel_path))[0])
            tags = fm.get("tags") if isinstance(fm.get("tags"), list) else []
            haystack = f"{rel_path}\n{title}\n{' '.join(str(t) for t in tags)}\n{body}".lower()

            score = 0
            if q and q in title.lower():
                score += 10
            if q and q in haystack:
                score += 5
            for tok in tokens:
                if tok in title.lower():
                    score += 3
                if tok in haystack:
                    score += 1
            if not q:
                score = 1

            if score <= 0:
                continue

            snippet = ""
            if body.strip():
                body_lines = [ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("<!--")]
                matched_line = next(
                    (ln for ln in body_lines if (q and q in ln.lower()) or any(tok in ln.lower() for tok in tokens)),
                    body_lines[0] if body_lines else "",
                )
                snippet = matched_line[:240]

            hits.append({
                "path": rel_path,
                "title": title,
                "score": score,
                "tags": tags,
                "snippet": snippet,
            })

        hits.sort(key=lambda item: (-item["score"], item["path"]))
        return hits[:lim]

    def read_vault_note(self, path_or_title):
        """Read a vault Markdown note by relative path, filename stem, or YAML title."""
        target = str(path_or_title or "").strip()
        if not target:
            return {"found": False, "error": "Empty path_or_title"}

        norm_target = target.replace("\\", "/").lstrip("/")
        if ".." in norm_target.split("/"):
            return {"found": False, "error": "Invalid path traversal"}

        files = self._iter_vault_markdown_files()
        chosen = None
        target_lower = norm_target.lower()
        target_stem = os.path.splitext(os.path.basename(target_lower))[0]

        for rel_path, full_path in files:
            rel_lower = rel_path.lower()
            stem_lower = os.path.splitext(os.path.basename(rel_lower))[0]
            if rel_lower == target_lower or rel_lower == f"{target_lower}.md" or stem_lower == target_stem:
                chosen = (rel_path, full_path)
                break

        if chosen is None:
            for rel_path, full_path in files:
                try:
                    with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
                        fm, _ = _parse_frontmatter(f.read())
                    if str(fm.get("title", "")).strip().lower() == target_lower:
                        chosen = (rel_path, full_path)
                        break
                except OSError:
                    continue

        if chosen is None:
            return {"found": False, "error": f"Note not found: {target}"}

        rel_path, full_path = chosen
        with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
            raw = f.read()
        fm, body = _parse_frontmatter(raw)
        title = str(fm.get("title") or os.path.splitext(os.path.basename(rel_path))[0])
        return {
            "found": True,
            "path": rel_path,
            "title": title,
            "frontmatter": fm,
            "content": self._sanitize(body),
        }

    def get_compact_startup_context(self, max_chars=1200):
        """Return a compact (~150-300 token) startup context from Profile.md + today's tasks/reminders."""
        parts = []

        profile_path = os.path.join(self.vault_dir, "Profile.md")
        if os.path.isfile(profile_path):
            try:
                with open(profile_path, "r", encoding="utf-8", errors="ignore") as f:
                    fm, _ = _parse_frontmatter(f.read())
                prof = fm.get("active_profile", "default")
                addr = fm.get("user_address", "Boss")
                mode = fm.get("speaking_mode", "casual")
                parts.append(f"[VAULT PROFILE]: active={prof}, user_address={addr}, speaking_mode={mode}")
            except OSError:
                pass

        if self.memory_engine is not None:
            tasks = self.memory_engine.list_tasks(status="pending")[:5]
            reminders = self.memory_engine.list_reminders(status="active")[:5]
            if tasks:
                task_str = "; ".join(t["task_name"] for t in tasks)
                parts.append(f"[PENDING TASKS]: {task_str}")
            if reminders:
                rem_str = "; ".join(f"{r['reminder_text']} ({r['remind_at']})" for r in reminders)
                parts.append(f"[ACTIVE REMINDERS]: {rem_str}")
        else:
            inbox_path = os.path.join(self.vault_dir, "Tasks", "Inbox.md")
            if os.path.isfile(inbox_path):
                try:
                    with open(inbox_path, "r", encoding="utf-8", errors="ignore") as f:
                        _, body = _parse_frontmatter(f.read())
                    open_items = [ln.strip() for ln in body.splitlines() if ln.strip().startswith("- [ ]")][:6]
                    if open_items:
                        parts.append("[OPEN INBOX]: " + "; ".join(open_items))
                except OSError:
                    pass

        today = datetime.date.today().isoformat()
        daily_path = os.path.join(self.vault_dir, "Daily", f"{today}.md")
        if os.path.isfile(daily_path):
            try:
                with open(daily_path, "r", encoding="utf-8", errors="ignore") as f:
                    _, body = _parse_frontmatter(f.read())
                recent = [ln.strip() for ln in body.splitlines() if ln.strip().startswith("- `")][-2:]
                if recent:
                    parts.append("[RECENT TODAY]: " + " | ".join(recent))
            except OSError:
                pass

        combined = self._sanitize("\n".join(parts)).strip()
        if len(combined) > max_chars:
            combined = combined[: max(0, max_chars - 3)].rstrip() + "..."
        return combined
