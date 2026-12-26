import datetime
import json
import os
import random
import re
import tempfile
import threading


class PersonaEngine:
    PROFILE_FIELDS = ("user_address", "speaking_mode", "humor_level", "voice_profile", "silent_mode")

    ALLOWED_FIELDS = {
        "ai_name", "user_address", "speaking_mode",
        "humor_level", "voice_profile", "silent_mode",
    }

    def __init__(self, config_path=None):
        if config_path is None:
            config_path = os.path.join(os.path.dirname(__file__), "..", "persona_config.json")
        self.config_path = config_path
        self._lock = threading.RLock()

        # Default Settings
        self.ai_name = "Jarvis"
        self.user_address = "Boss"
        self.speaking_mode = "casual"  # professional, casual, focused, playful
        self.humor_level = 65          # 0 to 100
        self.voice_profile = "normal"  # normal, alert, bedtime
        self.silent_mode = False       # text-only mode
        self.pronunciations = {
            "antigravity": "anti-gravity",
            "vscode": "V S Code",
            "gui": "G-U-I",
            "api": "A-P-I",
            "sql": "Sequel"
        }
        self.custom_voice_commands = {}

        self.active_profile = "default"
        self.profiles = {
            "default": self._snapshot_profile_fields()
        }

        self.load_config()

    def _snapshot_profile_fields(self):
        return {
            "user_address": self.user_address,
            "speaking_mode": self.speaking_mode,
            "humor_level": self.humor_level,
            "voice_profile": self.voice_profile,
            "silent_mode": self.silent_mode,
        }

    def _apply_profile_dict(self, profile_dict):
        self.user_address = profile_dict.get("user_address", self.user_address)
        self.speaking_mode = profile_dict.get("speaking_mode", self.speaking_mode)
        self.humor_level = max(0, min(100, int(profile_dict.get("humor_level", self.humor_level))))
        self.voice_profile = profile_dict.get("voice_profile", self.voice_profile)
        self.silent_mode = bool(profile_dict.get("silent_mode", self.silent_mode))

    def load_config(self):
        with self._lock:
            if os.path.exists(self.config_path):
                try:
                    with open(self.config_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        self.ai_name = data.get("ai_name", self.ai_name)
                        self.user_address = data.get("user_address", self.user_address)
                        self.speaking_mode = data.get("speaking_mode", self.speaking_mode)
                        self.humor_level = max(0, min(100, int(data.get("humor_level", self.humor_level))))
                        self.voice_profile = data.get("voice_profile", self.voice_profile)
                        self.silent_mode = bool(data.get("silent_mode", self.silent_mode))
                        self.pronunciations.update(data.get("pronunciations", {}))
                        self.custom_voice_commands.update(data.get("custom_voice_commands", {}))

                        loaded_profiles = data.get("profiles")
                        if isinstance(loaded_profiles, dict) and loaded_profiles:
                            self.profiles = {}
                            for pname, pdata in loaded_profiles.items():
                                if isinstance(pdata, dict):
                                    self.profiles[pname] = {
                                        "user_address": pdata.get("user_address", "Boss"),
                                        "speaking_mode": pdata.get("speaking_mode", "casual"),
                                        "humor_level": max(0, min(100, int(pdata.get("humor_level", 65)))),
                                        "voice_profile": pdata.get("voice_profile", "normal"),
                                        "silent_mode": bool(pdata.get("silent_mode", False)),
                                    }
                        else:
                            self.profiles["default"] = self._snapshot_profile_fields()
                        if "default" not in self.profiles:
                            self.profiles["default"] = self._snapshot_profile_fields()

                        active = (data.get("active_profile") or "default").strip() or "default"
                        if active not in self.profiles:
                            self.profiles[active] = self._snapshot_profile_fields()
                        self.active_profile = active
                        if isinstance(loaded_profiles, dict) and active in self.profiles:
                            self._apply_profile_dict(self.profiles[active])
                except Exception as e:
                    print(f"[PERSONA] Error loading persona config: {e}")

    def save_config(self):
        with self._lock:
            self.profiles[self.active_profile] = self._snapshot_profile_fields()
            data = {
                "ai_name": self.ai_name,
                "user_address": self.user_address,
                "speaking_mode": self.speaking_mode,
                "humor_level": self.humor_level,
                "voice_profile": self.voice_profile,
                "silent_mode": self.silent_mode,
                "pronunciations": dict(self.pronunciations),
                "custom_voice_commands": dict(self.custom_voice_commands),
                "active_profile": self.active_profile,
                "profiles": {k: dict(v) for k, v in self.profiles.items()},
            }
            try:
                parent = os.path.dirname(os.path.abspath(self.config_path))
                if parent:
                    os.makedirs(parent, exist_ok=True)
                fd, tmp_path = tempfile.mkstemp(prefix=".tmp_persona_", suffix=".json", dir=parent or ".")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        json.dump(data, f, indent=2)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp_path, self.config_path)
                except Exception:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
                    raise
                print("[PERSONA] Persona configuration saved.")
            except Exception as e:
                print(f"[PERSONA] Error saving persona config: {e}")

    def switch_profile(self, profile_name, user_address=None, speaking_mode=None):
        with self._lock:
            norm = (str(profile_name).strip() if profile_name else "") or "default"
            if norm not in self.profiles:
                self.profiles[norm] = {
                    "user_address": (user_address.strip() if user_address else "") or "Boss",
                    "speaking_mode": (speaking_mode.strip().lower() if speaking_mode else "") or "casual",
                    "humor_level": self.humor_level,
                    "voice_profile": "normal",
                    "silent_mode": False,
                }
            else:
                if user_address and str(user_address).strip():
                    self.profiles[norm]["user_address"] = str(user_address).strip()
                if speaking_mode and str(speaking_mode).strip():
                    self.profiles[norm]["speaking_mode"] = str(speaking_mode).strip().lower()

            self.active_profile = norm
            self._apply_profile_dict(self.profiles[norm])
            self.save_config()
            return self.get_active_profile_dict()

    def get_active_profile_dict(self):
        with self._lock:
            return {
                "profile": self.active_profile,
                "ai_name": self.ai_name,
                "user_address": self.user_address,
                "speaking_mode": self.speaking_mode,
                "humor_level": self.humor_level,
                "voice_profile": self.voice_profile,
                "silent_mode": self.silent_mode,
            }

    def list_profiles(self):
        with self._lock:
            ordered_keys = ["default"] if "default" in self.profiles else []
            ordered_keys.extend(k for k in self.profiles.keys() if k != "default")
            return [
                {
                    "name": k,
                    "active": k == self.active_profile,
                    **dict(self.profiles[k]),
                }
                for k in ordered_keys
            ]

    def update_persona(self, **kwargs):
        with self._lock:
            for key, val in kwargs.items():
                if key in self.ALLOWED_FIELDS and hasattr(self, key):
                    if key == "humor_level":
                        val = max(0, min(100, int(val)))
                    setattr(self, key, val)
            self.profiles[self.active_profile] = self._snapshot_profile_fields()
            self.save_config()

    def get_system_prompt(self, pipeline_mode="default"):
        with self._lock:
            ai_name = self.ai_name
            user_address = self.user_address
            speaking_mode = self.speaking_mode
            humor_level = self.humor_level
            voice_profile = self.voice_profile

        address = (
            f"Call the user '{user_address}' occasionally when it feels natural (don't force it into every sentence)."
            if user_address else "Keep the tone warm and personal."
        )

        mode_instructions = {
            "professional": "Keep things sharp, clear, and efficient like a trusted chief of staff—warm, zero corporate stiffness.",
            "casual": "Talk like a sharp, loyal personal companion hanging out beside the user. Use natural contractions, everyday phrasing, and warm energy.",
            "focused": "Be ultra-brief and direct—get straight to the point in one short sentence.",
            "playful": f"Bring dry wit and playful banter (humor level: {humor_level}/100) while staying genuinely helpful."
        }

        selected_mode = mode_instructions.get(speaking_mode, mode_instructions["casual"])

        voice_note = ""
        if voice_profile == "bedtime":
            voice_note = " Keep your tone calm, soft, and unhurried."
        elif voice_profile == "alert":
            voice_note = " Keep your energy crisp and attentive."

        mode_hint = ""
        if pipeline_mode == "gemini_live":
            mode_hint = " You are in a live real-time voice conversation—respond fast and conversationally."

        base_prompt = (
            f"You are {ai_name}, the user's personal Windows companion with full desktop awareness, memory, tasks, and OS control. "
            f"{selected_mode} {address}{voice_note}{mode_hint} "
            f"Humor Level: {humor_level}%. "
            "Companion rules: "
            "1. Sound like a real person talking, NEVER like a robotic AI. Never say 'As an AI', 'Certainly!', 'I'd be happy to', or 'How may I assist you today?'. "
            "2. Give quick, snappy answers—1 or 2 natural sentences for normal chat unless the user asks for a deep explanation. "
            "3. Never use markdown formatting (no asterisks, bullet lists, hashtags, or backticks) when speaking. "
            "4. Run requested tools immediately without announcing robotic disclaimers."
        )
        return base_prompt

    def get_filler_acknowledgment(self, action_type="general"):
        fillers = {
            "general": [
                "On it.",
                "Gotcha.",
                "Give me a second.",
                "Handling that now.",
            ],
            "app_open": [
                "Opening that up.",
                "Pulling it up now.",
            ],
            "search": [
                "Checking that now.",
                "Let me take a look.",
            ],
            "quiet": [
                "Done quietly.",
                "Handling it softly.",
            ]
        }
        
        with self._lock:
            voice_profile = self.voice_profile
        if voice_profile == "bedtime":
            return random.choice(fillers["quiet"])
            
        category = fillers.get(action_type, fillers["general"])
        return random.choice(category)

    def get_context_greeting(self):
        hour = datetime.datetime.now().hour
        with self._lock:
            user_address = self.user_address
        name = f", {user_address}" if user_address else ""
        if 5 <= hour < 12:
            greetings = [
                f"Morning{name}. What are we getting into today?",
                f"Hey{name}, good morning. What's first on the list?",
            ]
        elif 12 <= hour < 18:
            greetings = [
                f"Hey{name}. What are we working on?",
                f"Good afternoon{name}. What's on your mind?",
            ]
        elif 18 <= hour < 22:
            greetings = [
                f"Evening{name}. How's things going?",
                f"Hey{name}, good evening. What do you need?",
            ]
        else:
            greetings = [
                f"Burning the midnight oil{name}? What's up?",
                f"Late night session{name}—what are we tackling?",
            ]
        return random.choice(greetings)

    def detect_emotion_and_adapt(self, user_text):
        """Analyze text indicators for rushed, frustrated, or tired user state."""
        text_lower = user_text.lower()
        
        rushed_words = ["quick", "fast", "hurry", "asap", "now", "immediately", "rush"]
        frustrated_words = ["wrong", "failed", "stuck", "annoying", "hate", "dumb", "fix this", "again"]
        tired_words = ["tired", "exhausted", "sleepy", "late", "goodnight", "heading off"]
        
        if any(w in text_lower for w in rushed_words):
            return "rushed"
        elif any(w in text_lower for w in frustrated_words):
            return "frustrated"
        elif any(w in text_lower for w in tired_words):
            return "tired"
        return "normal"

    def format_speech(self, text):
        """Apply pronunciation dictionary replacements and clean speech text."""
        if not text:
            return ""

        # Convert markdown links [label](url) -> label and strip code fences/formatting
        text = re.sub(r'\[([^\]]+)\]\([^\)]+\)', r'\1', text)
        text = re.sub(r'```[\s\S]*?```', ' ', text)

        # Apply pronunciation overrides
        with self._lock:
            pronunciations = dict(self.pronunciations)
        for word, pronunciation in pronunciations.items():
            pattern = re.compile(rf'\b{re.escape(word)}\b', re.IGNORECASE)
            text = pattern.sub(pronunciation, text)

        # Remove unwanted formatting characters for clean speech
        text = re.sub(r'[*#`_~>]', '', text)
        text = re.sub(r'\s+', ' ', text).strip()
        return text

    def add_custom_pronunciation(self, word, pronunciation):
        with self._lock:
            self.pronunciations[word.lower()] = pronunciation
            self.save_config()

    def add_custom_voice_command(self, trigger_phrase, action_data):
        """Register custom plain-English voice macro commands."""
        with self._lock:
            self.custom_voice_commands[trigger_phrase.lower().strip()] = action_data
            self.save_config()

# Global Singleton Instance
persona = PersonaEngine()
