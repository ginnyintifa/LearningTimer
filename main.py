from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import tkinter as tk
from datetime import date, datetime

# ── Configuration ─────────────────────────────────────────────────────────────

if getattr(sys, "frozen", False):
    # Running as a PyInstaller-packaged .app — write data to Application Support
    _data_dir = os.path.expanduser("~/Library/Application Support/LearningTimer")
    os.makedirs(_data_dir, exist_ok=True)
    DATA_FILE = os.path.join(_data_dir, "timer_data.json")
else:
    DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "timer_data.json")

BABY_INTERVAL = 20 * 60   # seconds between baby-check reminders
WARN_AT       = 60        # turn orange when ≤ this many seconds remain

TASKS = [
    "Pandas / NumPy  (VSCode)",
    "Review Old Projects  (Slides)",
    "Transcribe Old Code  (VSCode / RStudio)",
    "Vibe Coding  (VSCode)",
    "FastAI Course  (Chrome)",
    "Reading a Paper  (PDF Reader)",
    "Other",
]

# ── Auto-detection rules ──────────────────────────────────────────────────────
#
# Each rule maps (app name, optional URL patterns, optional window-title
# patterns) to a task index in TASKS above. Rules are checked top-to-bottom;
# the first full match wins. All string comparisons are case-insensitive
# substring matches.
#
# HOW TO ADD VSCODE PROJECT DETECTION:
#   VSCode window titles look like "filename.py — folder — Visual Studio Code".
#   Add your project folder name (or any unique keyword) to "titles".
#   Example: dict(apps=["code"], titles=["my_pandas_project"], task=0),
#
DETECTION_RULES: list[dict] = [
    # RStudio → Transcribe Old Code
    dict(apps=["rstudio"],                                                      task=2),
    # Chrome + Google Slides → Review Old Projects
    dict(apps=["google chrome", "chrome"],
         urls=["slides.google.com", "docs.google.com/presentation"],            task=1),
    # Chrome + FastAI → FastAI Course
    dict(apps=["google chrome", "chrome"],
         urls=["course.fast.ai", "fast.ai/", "fastai.github"],                 task=4),
    # VSCode + "transcribe" in window title → Transcribe Old Code
    dict(apps=["code", "visual studio code", "electron"],
         titles=["transcribe"],                                                 task=2),
    # VSCode + pandas/numpy keywords in window title → Pandas/NumPy
    dict(apps=["code", "visual studio code", "electron"],
         titles=["pandas", "numpy"],                                            task=0),
    # VSCode / Electron editor (any other project) → Vibe Coding
    # No title constraint needed: Slack/Discord/Notion expose their own app name,
    # not "Electron", so they won't reach this rule.
    dict(apps=["code", "visual studio code", "electron"],                          task=3),
    # PDF readers → Reading a Paper
    dict(apps=["preview", "adobe acrobat", "acrobat reader", "pdf expert",
               "skim", "pdf viewer", "foxit"],                                  task=5),
]

AUTO_SWITCH_DELAY = 12   # seconds before auto-switching to a detected task
DETECT_POLL_SECS  = 8    # how often (seconds) to poll the frontmost window

# Sentinel returned when the timer app itself is the focused window
_SELF_FOCUSED = "<<self>>"

# ── Helpers ───────────────────────────────────────────────────────────────────

def fmt(seconds: int) -> str:
    """Format seconds → 'H:MM:SS' (or 'MM:SS' when < 1 h)."""
    h, rem = divmod(abs(int(seconds)), 3600)
    m, s   = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def notify(title: str, body: str) -> None:
    """Send a macOS notification banner + sound (non-blocking)."""
    if sys.platform == "darwin":
        script = (
            f'display notification "{body}" with title "{title}" '
            f'sound name "Ping"'
        )
        subprocess.Popen(["osascript", "-e", script])


def _osascript(script: str, timeout: float = 3.0) -> str:
    """Run an AppleScript snippet and return stdout (empty string on error)."""
    try:
        r = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=timeout,
        )
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def _electron_active_workspace() -> str:
    """Return the folder path of the most recently active Cursor/VSCode workspace.

    Cursor and VSCode write a workspace.json (with the folder URI) and a
    state.vscdb (updated while you work) under:
      ~/Library/Application Support/{Cursor,Code}/User/workspaceStorage/<hash>/
    The entry with the newest state.vscdb is the currently active workspace.
    """
    storage_roots = [
        "~/Library/Application Support/Cursor/User/workspaceStorage",
        "~/Library/Application Support/Code/User/workspaceStorage",
    ]
    best_path  = ""
    best_mtime = 0.0
    for root in storage_roots:
        root = os.path.expanduser(root)
        if not os.path.isdir(root):
            continue
        for entry in os.listdir(root):
            ws_json = os.path.join(root, entry, "workspace.json")
            if not os.path.isfile(ws_json):
                continue
            try:
                # state.vscdb is updated as you work — use it as the activity clock
                state_db = os.path.join(root, entry, "state.vscdb")
                mtime = (os.path.getmtime(state_db) if os.path.isfile(state_db)
                         else os.path.getmtime(ws_json))
                if mtime <= best_mtime:
                    continue
                with open(ws_json) as f:
                    data = json.load(f)
                folder = data.get("folder", "")
                if folder.startswith("file://"):
                    folder = folder[len("file://"):]
                if folder:
                    best_mtime = mtime
                    best_path  = folder
            except Exception:
                pass
    return best_path


def get_frontmost() -> tuple[str, str]:
    """Return (app_name, window_title) of the frontmost macOS application.

    For Electron-based editors (Cursor, VSCode forks) that don't expose a
    window title via accessibility APIs, falls back to reading the editor's
    workspaceStorage to find the currently active project folder.
    """
    out = _osascript("""
        tell application "System Events"
            set a to first application process whose frontmost is true
            set n to name of a
            try
                set w to name of front window of a
            on error
                set w to ""
            end try
        end tell
        return n & "|" & w
    """)
    if "|" in out:
        app, _, title = out.partition("|")
        app, title = app.strip(), title.strip()
    else:
        app, title = out.strip(), ""

    # Electron-based editors return an empty window title via System Events.
    # Fall back to the most recently active workspace from the editor's storage.
    if not title and "electron" in app.lower():
        title = _electron_active_workspace()

    return app, title


def get_chrome_url() -> str:
    """Return the URL of Chrome's active tab (empty string on failure)."""
    return _osascript("""
        tell application "Google Chrome"
            if (count windows) > 0 then
                return URL of active tab of front window
            end if
            return ""
        end tell
    """)


# ── App ───────────────────────────────────────────────────────────────────────

class TimerApp:
    # Warm light theme
    BG      = "#f9f8f6"   # warm off-white
    SURFACE = "#ffffff"   # white cards
    OVERLAY = "#e8e3dd"   # warm borders
    TEXT    = "#1c1917"   # near-black
    SUBTEXT = "#78716c"   # muted warm gray
    MAUVE   = "#6d28d9"   # purple accent
    GREEN   = "#15803d"   # forest green
    RED     = "#be123c"   # crimson
    PEACH   = "#c2410c"   # deep orange
    BASE    = "#ede9e4"   # warm gray status bar
    TEAL    = "#0f766e"   # dark teal
    BABY_BG = "#fef9c3"   # soft yellow baby section

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Learning Timer  👶")
        self.root.resizable(False, False)
        self.root.configure(bg=self.BG)

        self.today = str(date.today())
        self.data  = self._load_data()

        # Task timer state
        self.active_task:   str | None      = None
        self.session_start: datetime | None = None

        # Baby reminder state
        self.baby_remaining = BABY_INTERVAL
        self.baby_alerted   = False

        # Detection state
        self.auto_detect     = tk.BooleanVar(value=True)
        self._last_detected: str | None = None   # task name, None, or _SELF_FOCUSED
        self._pending_id:    str | None = None   # root.after handle
        self._stop_detect    = threading.Event()

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._tick()
        self._start_detection()

    # ── Persistence ───────────────────────────────────────────────────────────

    def _load_data(self) -> dict:
        if os.path.exists(DATA_FILE):
            with open(DATA_FILE) as f:
                data = json.load(f)
        else:
            data = {}
        today_entry = data.setdefault(self.today, {})
        for t in TASKS:
            today_entry.setdefault(t, 0)
        return data

    def _save_data(self) -> None:
        with open(DATA_FILE, "w") as f:
            json.dump(self.data, f, indent=2)

    # ── UI ────────────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        F       = ("Helvetica", 13)
        F_BOLD  = ("Helvetica", 13, "bold")
        F_SMALL = ("Helvetica", 11)
        F_MONO  = ("Menlo", 13)
        F_BABY  = ("Menlo", 20, "bold")

        # ── Baby section (warm yellow panel) ──────────────────────────────────
        baby_frame = tk.Frame(self.root, bg=self.BABY_BG)
        baby_frame.pack(fill="x", padx=12, pady=(12, 4))

        tk.Label(baby_frame, text="👶", bg=self.BABY_BG,
                 font=("Helvetica", 24)).pack(side="left", padx=(12, 6), pady=10)

        self.baby_label = tk.Label(
            baby_frame, text="", bg=self.BABY_BG, fg=self.TEXT, font=F_BABY,
        )
        self.baby_label.pack(side="left")

        btn_row = tk.Frame(baby_frame, bg=self.BABY_BG)
        btn_row.pack(side="right", padx=10)
        for label, cmd in [("Remind Now", self._fire_baby_alert),
                            ("Reset",      self._reset_baby)]:
            tk.Button(
                btn_row, text=label, command=cmd,
                bg=self.OVERLAY, fg=self.TEXT, relief="flat", padx=10, pady=3,
                activebackground=self.MAUVE, activeforeground="#ffffff",
                font=F_SMALL,
            ).pack(side="left", padx=4, pady=8)

        # ── Date header ───────────────────────────────────────────────────────
        tk.Label(
            self.root,
            text=datetime.now().strftime("%A, %B %-d, %Y"),
            bg=self.BG, fg=self.SUBTEXT, font=("Helvetica", 12),
        ).pack(pady=(8, 2))

        # ── Task list ─────────────────────────────────────────────────────────
        outer = tk.Frame(self.root, bg=self.BG)
        outer.pack(fill="x", padx=14, pady=4)
        outer.columnconfigure(0, weight=1)

        tk.Label(outer, text="Task",  bg=self.BG, fg=self.SUBTEXT,
                 font=F_SMALL, anchor="w").grid(row=0, column=0, sticky="w")
        tk.Label(outer, text="Today", bg=self.BG, fg=self.SUBTEXT,
                 font=F_SMALL).grid(row=0, column=1, padx=(24, 8))
        tk.Frame(outer, bg=self.OVERLAY, height=1).grid(
            row=1, column=0, columnspan=3, sticky="ew", pady=3)

        self.time_labels: dict[str, tk.Label]  = {}
        self.buttons:     dict[str, tk.Button] = {}

        for i, task in enumerate(TASKS):
            row = i + 2
            tk.Label(
                outer, text=task, bg=self.BG, fg=self.TEXT,
                font=F, anchor="w",
            ).grid(row=row, column=0, sticky="w", pady=4, padx=(0, 12))

            lbl = tk.Label(
                outer, text="00:00", bg=self.BG, fg=self.MAUVE,
                font=F_MONO, width=7, anchor="e",
            )
            lbl.grid(row=row, column=1, padx=(24, 8), pady=4)
            self.time_labels[task] = lbl

            btn = tk.Button(
                outer, text="▶", width=3,
                command=lambda t=task: self._toggle(t),
                bg=self.GREEN, fg="#ffffff",
                font=F_BOLD, relief="flat", padx=4,
                activebackground=self.MAUVE, activeforeground="#ffffff",
            )
            btn.grid(row=row, column=2, pady=4)
            self.buttons[task] = btn

        # ── Auto-detect bar ───────────────────────────────────────────────────
        detect_frame = tk.Frame(self.root, bg=self.SURFACE)
        detect_frame.pack(fill="x", padx=12, pady=(6, 0))

        tk.Label(detect_frame, text="🔍", bg=self.SURFACE,
                 font=("Helvetica", 14)).pack(side="left", padx=(12, 4), pady=6)

        self.detect_label = tk.Label(
            detect_frame, text="Starting detection…",
            bg=self.SURFACE, fg=self.SUBTEXT, font=F_SMALL,
        )
        self.detect_label.pack(side="left", pady=6)

        tk.Button(
            detect_frame, text="📊 Stats", command=self._open_stats,
            bg=self.OVERLAY, fg=self.TEXT, relief="flat", padx=10, pady=3,
            activebackground=self.MAUVE, activeforeground="#ffffff",
            font=F_SMALL,
        ).pack(side="right", padx=(0, 8))

        tk.Checkbutton(
            detect_frame, text="Auto-switch",
            variable=self.auto_detect, command=self._on_auto_detect_toggle,
            bg=self.SURFACE, fg=self.SUBTEXT,
            selectcolor=self.BG,
            activebackground=self.SURFACE, activeforeground=self.TEXT,
            font=F_SMALL,
        ).pack(side="right", padx=4)

        # ── Status bar ────────────────────────────────────────────────────────
        bar = tk.Frame(self.root, bg=self.BASE)
        bar.pack(fill="x", pady=(4, 0))

        self.active_label = tk.Label(
            bar, text="No task running",
            bg=self.BASE, fg=self.SUBTEXT, font=("Helvetica", 12),
        )
        self.active_label.pack(side="left", padx=14, pady=6)

        self.session_label = tk.Label(
            bar, text="", bg=self.BASE, fg=self.TEXT, font=("Menlo", 12),
        )
        self.session_label.pack(side="left")

        self.total_label = tk.Label(
            bar, text="", bg=self.BASE, fg=self.SUBTEXT, font=("Helvetica", 12),
        )
        self.total_label.pack(side="right", padx=14, pady=6)

        self._refresh()

    # ── Task control ──────────────────────────────────────────────────────────

    def _toggle(self, task: str) -> None:
        if self.active_task == task:
            self._stop()
        else:
            self._stop()
            self._start(task)

    def _start(self, task: str) -> None:
        self.active_task   = task
        self.session_start = datetime.now()
        self.buttons[task].config(text="■", bg=self.RED, fg="#ffffff")

    def _stop(self) -> None:
        if self.active_task:
            if self.session_start:
                elapsed = int((datetime.now() - self.session_start).total_seconds())
                self.data[self.today][self.active_task] = (
                    self.data[self.today].get(self.active_task, 0) + elapsed
                )
                self._save_data()
            self.buttons[self.active_task].config(text="▶", bg=self.GREEN, fg="#ffffff")
        self.active_task   = None
        self.session_start = None

    # ── Baby reminder ─────────────────────────────────────────────────────────

    def _reset_baby(self) -> None:
        self.baby_remaining = BABY_INTERVAL
        self.baby_alerted   = False

    def _fire_baby_alert(self) -> None:
        notify("👶 Baby Reminder", "Time to check on your little one!")
        self.root.lift()
        self._reset_baby()

    # ── Auto-detection ────────────────────────────────────────────────────────

    def _start_detection(self) -> None:
        t = threading.Thread(target=self._detect_loop, daemon=True)
        t.start()

    def _detect_loop(self) -> None:
        """Background thread: poll every DETECT_POLL_SECS seconds."""
        while not self._stop_detect.is_set():
            try:
                task = self._identify_task()
            except Exception:
                task = None
            # Always update UI on the main thread
            self.root.after(0, lambda t=task: self._handle_detection(t))
            self._stop_detect.wait(DETECT_POLL_SECS)

    def _identify_task(self) -> str | None:
        """Return the matching task name, _SELF_FOCUSED, or None."""
        if sys.platform != "darwin":
            return None

        app, title = get_frontmost()
        app_l      = app.lower()
        title_l    = title.lower()

        # If our own app is focused, don't change the detection state
        if "python" in app_l or "learning timer" in app_l:
            return _SELF_FOCUSED

        # For browsers, also fetch the active tab URL
        url = ""
        if any(b in app_l for b in ["chrome", "safari", "firefox"]):
            url = get_chrome_url().lower()

        for rule in DETECTION_RULES:
            # Must match at least one app pattern
            apps = [a.lower() for a in rule.get("apps", [])]
            if not any(a in app_l for a in apps):
                continue
            # If URL patterns are specified, at least one must match
            urls = [u.lower() for u in rule.get("urls", [])]
            if urls and not any(u in url for u in urls):
                continue
            # If title patterns are specified, at least one must match
            titles = [t.lower() for t in rule.get("titles", [])]
            if titles and not any(t in title_l for t in titles):
                continue
            return TASKS[rule["task"]]

        # App is active but didn't match any specific rule → Other
        if app:
            return TASKS[6]
        return None

    def _handle_detection(self, task: str | None) -> None:
        """Called on the main thread with each new detection result."""
        # Skip update when our own window is focused
        if task is _SELF_FOCUSED:
            return

        if task == self._last_detected:
            return   # nothing changed
        self._last_detected = task

        # Cancel any pending auto-switch from the previous detection
        if self._pending_id is not None:
            self.root.after_cancel(self._pending_id)
            self._pending_id = None

        # Update the detection label
        if task:
            already = task == self.active_task
            self.detect_label.config(
                text=f"Detected: {task}" + ("  ✓" if already else ""),
                fg=self.TEAL if already else self.TEXT,
            )
        else:
            self.detect_label.config(text="No app matched", fg=self.SUBTEXT)

        # Schedule an auto-switch if the detected task differs from the active one
        if task and task != self.active_task and self.auto_detect.get():
            self._pending_id = self.root.after(
                AUTO_SWITCH_DELAY * 1000,
                lambda t=task: self._auto_switch(t),
            )

    def _auto_switch(self, task: str) -> None:
        self._pending_id = None
        if task and self.auto_detect.get() and task != self.active_task:
            self._toggle(task)

    def _on_auto_detect_toggle(self) -> None:
        if not self.auto_detect.get() and self._pending_id is not None:
            self.root.after_cancel(self._pending_id)
            self._pending_id = None

    def _open_stats(self) -> None:
        StatsWindow(self.root, self.data)

    # ── Main loop ─────────────────────────────────────────────────────────────

    def _tick(self) -> None:
        self.baby_remaining -= 1
        if self.baby_remaining <= 0 and not self.baby_alerted:
            self._fire_baby_alert()
            self.baby_alerted = True
        self._refresh()
        self.root.after(1000, self._tick)

    def _refresh(self) -> None:
        # Baby countdown
        rem   = max(self.baby_remaining, 0)
        color = (self.RED   if rem == 0      else
                 self.PEACH if rem <= WARN_AT else
                 self.TEXT)
        self.baby_label.config(text=f"  Next check in  {fmt(rem)}", fg=color)

        # Task timers
        for task in TASKS:
            saved = self.data[self.today].get(task, 0)
            live  = (
                int((datetime.now() - self.session_start).total_seconds())
                if self.active_task == task and self.session_start else 0
            )
            self.time_labels[task].config(text=fmt(saved + live))

        # Status bar
        if self.active_task and self.session_start:
            sess = int((datetime.now() - self.session_start).total_seconds())
            self.active_label.config(text=self.active_task, fg=self.MAUVE)
            self.session_label.config(text=f"  ·  session {fmt(sess)}")
        else:
            self.active_label.config(text="No task running", fg=self.SUBTEXT)
            self.session_label.config(text="")

        # Daily total
        total = sum(self.data[self.today].values())
        if self.active_task and self.session_start:
            total += int((datetime.now() - self.session_start).total_seconds())
        self.total_label.config(text=f"Total  {fmt(total)}")

    # ── Close ─────────────────────────────────────────────────────────────────

    def _on_close(self) -> None:
        self._stop_detect.set()
        self._stop()
        self.root.destroy()


# ── Stats window ─────────────────────────────────────────────────────────────

class StatsWindow:
    # One colour per task (same order as TASKS)
    COLORS = [
        "#89b4fa",  # Pandas/NumPy         - blue
        "#a6e3a1",  # Review Old Projects  - green
        "#f9e2af",  # Transcribe Old Code  - yellow
        "#cba6f7",  # Vibe Coding          - mauve
        "#f38ba8",  # FastAI Course        - red
        "#a78bfa",  # Reading a Paper     - violet
        "#94e2d5",  # Other               - teal
    ]

    def __init__(self, parent: tk.Tk, data: dict) -> None:
        self.win = tk.Toplevel(parent)
        self.win.title("Learning Stats")
        self.win.configure(bg=TimerApp.BG)
        self.win.minsize(640, 420)

        self.data     = data
        self.days_var = tk.IntVar(value=14)

        self._build_controls()
        self._build_canvas()
        self._redraw()

    def _build_controls(self) -> None:
        ctrl = tk.Frame(self.win, bg=TimerApp.BG)
        ctrl.pack(fill="x", padx=14, pady=(12, 4))

        tk.Label(ctrl, text="Show last:", bg=TimerApp.BG, fg=TimerApp.TEXT,
                 font=("Helvetica", 11)).pack(side="left")

        for value, label in [(7, "7 days"), (14, "14 days"), (30, "30 days"), (0, "All")]:
            tk.Radiobutton(
                ctrl, text=label, variable=self.days_var, value=value,
                command=self._redraw,
                bg=TimerApp.BG, fg=TimerApp.SUBTEXT,
                selectcolor=TimerApp.OVERLAY,
                activebackground=TimerApp.BG, activeforeground=TimerApp.TEXT,
                font=("Helvetica", 11),
            ).pack(side="left", padx=8)

        tk.Button(
            ctrl, text="⟳ Refresh", command=self._redraw,
            bg=TimerApp.OVERLAY, fg=TimerApp.TEXT, relief="flat", padx=8, pady=2,
            activebackground=TimerApp.MAUVE, activeforeground=TimerApp.BASE,
            font=("Helvetica", 10),
        ).pack(side="right")

    def _build_canvas(self) -> None:
        try:
            import matplotlib
            matplotlib.use("TkAgg")
            from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
            from matplotlib.figure import Figure
        except ImportError:
            tk.Label(
                self.win,
                text="matplotlib not installed.\nRun: uv add matplotlib",
                bg=TimerApp.BG, fg=TimerApp.RED, font=("Helvetica", 12),
            ).pack(expand=True)
            self._ready = False
            return

        self._ready  = True
        self._Figure = Figure
        self._Embed  = FigureCanvasTkAgg

        self.fig    = Figure(figsize=(11, 4.8), dpi=100, facecolor=TimerApp.BG)
        self.canvas = FigureCanvasTkAgg(self.fig, master=self.win)
        self.canvas.get_tk_widget().pack(fill="both", expand=True, padx=12, pady=(0, 12))

    def _redraw(self) -> None:
        if not getattr(self, "_ready", False):
            return

        import numpy as np

        self.fig.clear()

        n_days    = self.days_var.get()
        all_dates = sorted(self.data.keys())
        if n_days > 0:
            all_dates = all_dates[-n_days:]
        if not all_dates:
            return

        # hours[task_index, day_index]
        hours = np.zeros((len(TASKS), len(all_dates)))
        for j, d in enumerate(all_dates):
            day_data = self.data.get(d, {})
            for i, task in enumerate(TASKS):
                hours[i, j] = day_data.get(task, 0) / 3600

        x           = np.arange(len(all_dates))
        date_labels = [d[5:] for d in all_dates]   # "MM-DD"
        task_totals = hours.sum(axis=1)             # total hours per task over range
        day_totals  = hours.sum(axis=0)             # total hours per day
        grand_total = hours.sum()

        # ── Axes ──────────────────────────────────────────────────────────────
        ax = self.fig.add_subplot(111)
        ax.set_facecolor(TimerApp.SURFACE)
        for spine in ax.spines.values():
            spine.set_color(TimerApp.OVERLAY)

        # ── Stacked bars ──────────────────────────────────────────────────────
        bottom     = np.zeros(len(all_dates))
        short_name = [t.split("  ")[0] for t in TASKS]   # strip "(App)" suffix

        for i, (name, color) in enumerate(zip(short_name, self.COLORS)):
            if task_totals[i] == 0:
                continue
            label = f"{name}  ({task_totals[i]:.1f}h)"
            ax.bar(x, hours[i], bottom=bottom, label=label,
                   color=color, width=0.65,
                   edgecolor=TimerApp.BG, linewidth=0.5)
            bottom += hours[i]

        # Daily total labels above each bar
        for xi, total in zip(x, day_totals):
            if total > 0.05:
                ax.text(xi, total + 0.04, f"{total:.1f}h",
                        ha="center", va="bottom",
                        color=TimerApp.TEXT, fontsize=8)

        # ── Styling ───────────────────────────────────────────────────────────
        ax.set_xticks(x)
        ax.set_xticklabels(date_labels, rotation=45, ha="right",
                           color=TimerApp.SUBTEXT, fontsize=9)
        ax.tick_params(axis="y", colors=TimerApp.SUBTEXT, labelsize=9)
        ax.set_ylabel("Hours", color=TimerApp.SUBTEXT, fontsize=10)
        ax.set_ylim(0, max(day_totals.max() * 1.2, 0.5))
        ax.set_title(
            f"Learning time  ·  {all_dates[0]}  →  {all_dates[-1]}"
            f"  ·  total {grand_total:.1f} h",
            color=TimerApp.TEXT, fontsize=11, pad=10,
        )
        ax.legend(
            loc="upper left", fontsize=9,
            facecolor=TimerApp.SURFACE, edgecolor=TimerApp.OVERLAY,
            labelcolor=TimerApp.TEXT,
        )
        ax.grid(axis="y", color=TimerApp.OVERLAY, linewidth=0.5, alpha=0.6)

        self.fig.tight_layout(pad=1.5)
        self.canvas.draw()


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    root = tk.Tk()
    TimerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
