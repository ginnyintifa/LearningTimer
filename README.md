# Learning Timer 👶

A macOS desktop app that automatically tracks how much time you spend on different learning tasks — and reminds you to check on your baby every 20 minutes.

![Learning Timer screenshot](screenshot.png)

## Features

- **Auto-detection** — detects which app and project you're working in and switches the timer automatically
- **7 task categories** — tracks time across Pandas/NumPy, Review Old Projects, Transcribe Old Code, Vibe Coding, FastAI Course, Reading a Paper, and Other
- **Baby reminder** — countdown timer that sends a notification every 20 minutes
- **Daily stats** — stacked bar chart showing your learning time over the past 7, 14, or 30 days
- **Persistent data** — all time is saved to a local JSON file, survives restarts

---

## Requirements

- macOS (uses AppleScript / System Events for window detection)
- Python 3.11+ with [uv](https://github.com/astral-sh/uv)

---

## Run from source

```bash
git clone https://github.com/ginnyintifa/LearningTimer.git
cd LearningTimer
uv run main.py
```

---

## Build a standalone .app

```bash
bash build_app.sh
```

This produces `dist/Learning Timer.app`. Drag it to your `/Applications` folder or Desktop.

---

## First-time macOS permissions

The app needs two permissions to detect which window you're in. macOS will prompt you the first time, but if it doesn't:

1. **System Settings → Privacy & Security → Accessibility** — add and enable **Learning Timer**
2. **System Settings → Privacy & Security → Automation** — enable **Learning Timer → System Events**
3. **System Settings → Notifications** — enable **Script Editor** (this is what delivers the baby reminder notifications)

---

## Customising for your own workflow

All configuration is at the top of `main.py`:

### Tasks
Edit the `TASKS` list to rename or replace any of the 7 categories:
```python
TASKS = [
    "Pandas / NumPy  (VSCode)",
    "Review Old Projects  (Slides)",
    ...
]
```

### Detection rules
`DETECTION_RULES` maps apps and window titles to tasks. Rules are checked top-to-bottom; the first match wins.

```python
DETECTION_RULES = [
    # Chrome + Google Slides → Review Old Projects
    dict(apps=["google chrome"], urls=["slides.google.com"], task=1),

    # VSCode/Cursor + pandas folder → Pandas/NumPy
    dict(apps=["code", "electron"], titles=["pandas", "numpy"], task=0),

    # Any other VSCode/Cursor project → Vibe Coding
    dict(apps=["code", "electron"], task=3),
    ...
]
```

**To add your own project:**
- Find what your editor reports as its app name (the 🔍 detect bar shows "No rule for: AppName" when unmatched)
- Add the project folder name or a keyword from the window title to `titles`

**Note on Cursor / Electron-based editors:** Cursor doesn't expose a window title via macOS accessibility APIs. The app works around this by reading Cursor's workspace storage files (`~/Library/Application Support/Cursor/User/workspaceStorage/`) to detect the active project folder.

### Timing constants
```python
BABY_INTERVAL    = 20 * 60   # baby reminder interval in seconds
WARN_AT          = 60        # baby countdown turns orange at this many seconds
AUTO_SWITCH_DELAY = 12       # seconds before auto-switching to a detected task
DETECT_POLL_SECS  = 8        # how often to poll the frontmost window
```

---

## Data

Time is saved to `timer_data.json` (next to `main.py` when running from source, or `~/Library/Application Support/LearningTimer/timer_data.json` when running as a built app).

Format:
```json
{
  "2026-03-04": {
    "Pandas / NumPy  (VSCode)": 3600,
    "Vibe Coding  (VSCode)": 1800,
    ...
  }
}
```
