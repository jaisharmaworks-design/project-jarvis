import datetime
import requests
import urllib.parse

from core.memory_engine import MemoryEngine, memory


class ProductivityEngine:
    """Lean backward-compatible productivity façade delegating storage to MemoryEngine."""

    def __init__(self, db_path=None):
        self._is_singleton = db_path is None
        self._mem = memory if self._is_singleton else MemoryEngine(db_path=db_path)

    @property
    def db_path(self):
        return self._mem.db_path

    @property
    def active_profile(self):
        return self._mem.active_profile

    @active_profile.setter
    def active_profile(self, value):
        self._mem.set_active_profile(value)

    def set_active_profile(self, profile_name):
        return self._mem.set_active_profile(profile_name)

    def add_note(self, content, title="Note", category="study", profile=None):
        return self._mem.add_note(content, title=title, category=category, profile=profile)

    def list_notes(self, query="", limit=20, profile=None):
        return self._mem.list_notes(query=query, limit=limit, profile=profile)

    def delete_note(self, note_id, profile=None):
        return self._mem.delete_note(note_id, profile=profile)

    def add_reminder(self, reminder_text, minutes=None, seconds=None, remind_at_iso=None, profile=None):
        return self._mem.add_reminder(
            reminder_text,
            minutes=minutes,
            seconds=seconds,
            remind_at_iso=remind_at_iso,
            profile=profile,
        )

    def get_due_reminders(self):
        return self._mem.get_due_reminders()

    def mark_reminder_done(self, reminder_id):
        return self._mem.mark_reminder_done(reminder_id)

    def delete_reminder(self, reminder_id):
        return self._mem.delete_reminder(reminder_id)

    def list_reminders(self, status="active", profile=None):
        return self._mem.list_reminders(status=status, profile=profile)

    def add_task(self, task_name, category="general", priority="medium", due_date=None, profile=None):
        return self._mem.add_task(
            task_name,
            category=category,
            priority=priority,
            due_date=due_date,
            profile=profile,
        )

    def list_tasks(self, status="pending", profile=None):
        return self._mem.list_tasks(status=status, profile=profile)

    def complete_task(self, task_id):
        return self._mem.complete_task(task_id)

    def flush(self, timeout=2.0):
        self._mem.flush(timeout=timeout)

    def close(self):
        if self._is_singleton:
            self._mem.flush()
        else:
            self._mem.close()

    def get_weather(self, city="Delhi"):
        """Fetch current weather report using wttr.in."""
        try:
            encoded_city = urllib.parse.quote((city or "Delhi").strip() or "Delhi")
            resp = requests.get(f"https://wttr.in/{encoded_city}?format=%C+%t", timeout=5)
            if resp.status_code == 200 and resp.text.strip():
                return resp.text.strip()
        except Exception as e:
            return f"unavailable ({e})"
        return "unavailable right now"

    def generate_morning_briefing(self, user_name="Boss", city="Delhi"):
        """Generate a complete spoken Morning Briefing script."""
        now = datetime.datetime.now()
        date_str = now.strftime("%A, %B %d, %Y")
        weather = self.get_weather(city)
        tasks = self.list_tasks(status="pending")

        briefing = (
            f"Good morning, {user_name}! Today is {date_str}. "
            f"Weather forecast for {city} is {weather}. "
        )
        if tasks:
            briefing += f"You have {len(tasks)} pending tasks for today. Top priority: '{tasks[0]['task_name']}'. "
        else:
            briefing += "Your task list is clear for today. "

        briefing += "All systems are operational and standing by for your command."
        return briefing

    def generate_evening_review(self, user_name="Boss"):
        """Generate a complete spoken Evening Review script."""
        pending_tasks = self.list_tasks(status="pending")

        review = f"Good evening, {user_name}. Here is your end-of-day summary. "
        if pending_tasks:
            review += f"You have {len(pending_tasks)} remaining items to carry over to tomorrow. "
        else:
            review += "Great job today! All planned tasks were completed. "

        review += "I'm maintaining background surveillance and quiet night mode."
        return review

    def draft_email(self, recipient, subject, key_points, tone="formal"):
        """Draft email content based on tone preference."""
        safe_recipient = str(recipient or "there").strip()
        safe_subject = str(subject or "Follow-up").strip()
        safe_points = str(key_points or "").strip()
        tones = {
            "formal": (
                f"Dear {safe_recipient},\n\nI am writing to discuss {safe_subject}.\n\n"
                f"Points:\n- {safe_points}\n\nBest regards,\nJarvis Assistant"
            ),
            "friendly": (
                f"Hi {safe_recipient}!\n\nQuick note regarding {safe_subject}.\n\n"
                f"{safe_points}\n\nTalk soon!"
            ),
            "confident": (
                f"Hello {safe_recipient},\n\nRegarding {safe_subject}: {safe_points}.\n\n"
                f"Let's align on next steps."
            ),
        }
        return tones.get(tone, tones["formal"])


# Global Singleton Instance
productivity = ProductivityEngine()
