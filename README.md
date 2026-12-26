# JARVIS — Desktop Companion

Real-time voice, screen-context, and desktop-control companion for Windows 11, powered by Gemini Live (`models/gemini-4-live` with automatic failover), an Electron native desktop host with per-display click-through cursor overlays, Windows UI Automation (`FindAllBuildCache`), and persistent SQLite WAL memory.

## Prerequisites
- Windows 10/11 (ARM64 or x64)
- Python 3.12+
- Node.js 18+ (for the Electron desktop host)
- A Google Gemini API key

## Setup
1. Copy `.env.example` to `.env` and add your API key:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Install Python dependencies inside a virtual environment (`venv_stable`):
   ```powershell
   python -m venv venv_stable
   .\venv_stable\Scripts\pip install -r requirements.txt
   ```
3. Install Electron desktop dependencies:
   ```powershell
   cd desktop
   npm install
   ```

## Launch
- Run `python jarvis.py` (or create the desktop shortcut with `python update_shortcut.py`).
- Press `Alt+J` to toggle/wake the window and `Alt+Escape` for panic abort.

## Tests
```powershell
node test_mock.js
.\venv_stable\Scripts\python.exe -m unittest tests.test_backend_resilience -v
.\venv_stable\Scripts\python.exe -m unittest tests.test_e2e_integration -v
```

## Notes
- `.env`, local databases (`*.db*`), logs (`*.log`), `persona_config.json`, `JARVIS_Vault/`, `venv_stable/`, and `desktop/node_modules/` are excluded via `.gitignore`.
- No hardcoded API keys are stored in the repository.
