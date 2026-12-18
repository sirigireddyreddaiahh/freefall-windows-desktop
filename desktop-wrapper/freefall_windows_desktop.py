"""
Freefall Desktop for Windows (macOS-Parity Edition for Freefall v0.3.0)
-----------------------------------------------------------------------
Brings the macOS Freefall desktop experience to Windows on top of your installed
Freefall v0.3.0 MSI (C:\\Program Files\\Freefall):
  - Floating "The Drop" companion (7 animated states + flies toward target coords)
  - Transparent on-screen Guide/Dry-run target overlay (circle + label, cleared on Esc)
  - macOS-style dark popover window + System Tray icon
  - Push-to-talk Voice button (optional SpeechRecognition/PyAudio or OpenAI Whisper)
  - All 4 modes: Dry-run, Background (default), Drive, Guide
  - Private Mode dropdown auto-populated from running Windows apps
  - Built-in Brain manager, MCP Server toggle, Freefall Doctor button, & config.toml editor
  - Portable mode: detects ./freefall next to FreefallDesktop.exe or C:\\Program Files\\Freefall
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

# Optional native Windows system tray
try:
    import pystray
    from PIL import Image, ImageDraw

    HAS_TRAY = True
except Exception:
    HAS_TRAY = False

# Optional microphone voice input
try:
    import speech_recognition as sr  # type: ignore

    HAS_VOICE = True
except Exception:
    HAS_VOICE = False


# ---------------------------------------------------------------------------
# Theme & State Definitions
# ---------------------------------------------------------------------------
COLORS = {
    "bg": "#121418",
    "surface": "#1A1D24",
    "surface_alt": "#232833",
    "border": "#2E3544",
    "text": "#F3F5F9",
    "muted": "#9AA4B2",
    "accent": "#FF7A2F",
    "accent_hover": "#FF904F",
    "danger": "#EF4444",
    "success": "#22C55E",
    "warn": "#F59E0B",
    "info": "#38BDF8",
    "thinking": "#A855F7",
}

DROP_STATES = {
    "idle": ("#FF7A2F", "Idle"),
    "listening": ("#EC4899", "Listening..."),
    "starting": ("#F59E0B", "Starting brain..."),
    "thinking": ("#A855F7", "Thinking..."),
    "working": ("#38BDF8", "Working"),
    "paused": ("#F59E0B", "Awaiting OK"),
    "error": ("#EF4444", "Error"),
    "done": ("#22C55E", "Done"),
}

PROVIDER_PRESETS = [
    "fake:demo",
    "gemini:gemini-2.5-flash",
    "openai:gpt-4o",
    "anthropic:claude-sonnet-4-20250514",
    "openrouter:anthropic/claude-haiku-5.5",
    "ollama:qwen2.5vl:7b",
]

DECIDER_PRESETS = [
    "local",
    "openai:gpt-4o-mini",
    "gemini:gemini-2.5-flash",
]

MODES = [
    ("dry-run", "Dry-run", "Plans actions and highlights targets without clicking."),
    ("background", "Background", "Acts via Windows UI Automation while your mouse stays free."),
    ("drive", "Drive", "Controls your real mouse and keyboard. Press Esc twice to stop."),
    ("guide", "Guide", "Explains steps and highlights targets on screen without clicking."),
]

COORD_RE = re.compile(
    r"(?:click|move|point|hover|target|at)\s*\(?\s*(\d{1,4})\s*[,\s]\s*(\d{1,4})\s*\)?",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Config & Path Helpers
# ---------------------------------------------------------------------------
def get_app_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_config_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path.home() / ".config"
    cfg_dir = base / "FreefallDesktop"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    return cfg_dir / "settings.json"


def get_freefall_toml_path() -> Path:
    cfg = Path.home() / ".config" / "freefall" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    return cfg


def detect_default_paths() -> tuple[str, str, str]:
    """Return (brain_cmd, client_exe, freefall_cmd) preferring bundled ./freefall first."""
    candidates = [
        get_app_base_dir() / "freefall",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Freefall",
    ]
    for base in candidates:
        brain = base / "freefall-brain.cmd"
        client = base / "bin" / "freefall-windows.exe"
        cli = base / "freefall.cmd"
        if brain.exists() or client.exists():
            return str(brain), str(client), str(cli)

    brain_w = shutil.which("freefall-brain.cmd") or str(candidates[1] / "freefall-brain.cmd")
    client_w = shutil.which("freefall-windows.exe") or str(candidates[1] / "bin" / "freefall-windows.exe")
    cli_w = shutil.which("freefall.cmd") or shutil.which("freefall") or str(candidates[1] / "freefall.cmd")
    return brain_w, client_w, cli_w


def load_settings() -> dict:
    brain_d, client_d, cli_d = detect_default_paths()
    defaults = {
        "brain_path": brain_d,
        "client_path": client_d,
        "cli_path": cli_d,
        "provider": "fake:demo",
        "decider": "local",
        "mode": "dry-run",
        "private_app": "",
        "auto_start_brain": True,
        "show_overlay": True,
        "mcp_port": "8766",
        "GEMINI_API_KEY": "",
        "OPENAI_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "OPENROUTER_API_KEY": "",
    }
    cfg_path = get_config_path()
    if cfg_path.exists():
        try:
            saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                defaults.update(saved)
        except Exception:
            pass
    return defaults


def save_settings(data: dict) -> None:
    get_config_path().write_text(json.dumps(data, indent=2), encoding="utf-8")


def terminate_process_tree(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
        else:
            proc.terminate()
            proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def list_running_windows_apps() -> list[str]:
    """Return sorted unique process names (without .exe) for Private Mode picker."""
    if os.name != "nt":
        return ["", "notepad", "chrome", "msedge", "code"]
    try:
        out = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=3,
        )
        names = set()
        for line in out.splitlines():
            parts = line.split(",")
            if parts:
                proc = parts[0].strip('"').lower()
                if proc.endswith(".exe"):
                    proc = proc[:-4]
                if proc and proc not in ("svchost", "system", "idle", "conhost", "csrss", "lsass"):
                    names.add(proc)
        return [""] + sorted(names)
    except Exception:
        return ["", "notepad", "chrome", "msedge", "code", "explorer"]


# ---------------------------------------------------------------------------
# Transparent On-Screen Target Overlay (Guide / Dry-run visual drawings)
# ---------------------------------------------------------------------------
class ScreenHighlightOverlay(tk.Toplevel):
    """Draws a glowing circle + callout label at target (x, y) coordinates on Windows."""

    def __init__(self, master: tk.Tk):
        super().__init__(master)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg="#010203")
        if os.name == "nt":
            try:
                self.wm_attributes("-transparentcolor", "#010203")
            except Exception:
                pass
        self.w = 180
        self.h = 90
        self.canvas = tk.Canvas(
            self, width=self.w, height=self.h, bg="#010203", highlightthickness=0
        )
        self.canvas.pack()
        self._hide_after_id = None
        self.withdraw()

    def show_target(self, x: int, y: int, label: str = "Target", duration_ms: int = 4500) -> None:
        if self._hide_after_id is not None:
            try:
                self.after_cancel(self._hide_after_id)
            except Exception:
                pass
        self.canvas.delete("all")
        cx, cy = 42, 42
        # Outer pulsing ring + crisp target ring
        self.canvas.create_oval(cx - 26, cy - 26, cx + 26, cy + 26, outline=COLORS["accent"], width=3)
        self.canvas.create_oval(cx - 12, cy - 12, cx + 12, cy + 12, outline="#FFFFFF", width=2)
        self.canvas.create_oval(cx - 4, cy - 4, cx + 4, cy + 4, fill=COLORS["accent"], outline="")
        # Callout pill
        short = (label[:18] + "...") if len(label) > 20 else label
        self.canvas.create_rectangle(74, 28, 176, 56, fill="#14161A", outline=COLORS["accent"], width=1.5)
        self.canvas.create_text(125, 42, text=short, fill="#FFFFFF", font=("Segoe UI", 8, "bold"))

        pos_x = max(0, x - cx)
        pos_y = max(0, y - cy)
        self.geometry(f"{self.w}x{self.h}+{pos_x}+{pos_y}")
        self.deiconify()
        self.lift()
        self._hide_after_id = self.after(duration_ms, self.clear)

    def clear(self) -> None:
        self.withdraw()


# ---------------------------------------------------------------------------
# Floating "The Drop" Companion Widget
# ---------------------------------------------------------------------------
class DropCompanion(tk.Toplevel):
    """Draggable, always-on-top orb modeled after macOS Freefall's Drop."""

    def __init__(self, master: tk.Tk, on_toggle_popover):
        super().__init__(master)
        self.on_toggle_popover = on_toggle_popover
        self._drag_start = (0, 0)
        self._moved = False
        self._pulse_phase = 0
        self._state_key = "idle"

        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg="#010203")
        if os.name == "nt":
            try:
                self.wm_attributes("-transparentcolor", "#010203")
            except Exception:
                pass

        self.size = 60
        self.canvas = tk.Canvas(
            self,
            width=self.size,
            height=self.size,
            bg="#010203",
            highlightthickness=0,
            cursor="hand2",
        )
        self.canvas.pack()

        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        self._home_pos = (sw - 88, sh - 124)
        self.geometry(f"{self.size}x{self.size}+{self._home_pos[0]}+{self._home_pos[1]}")

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)

        self._draw()
        self._animate()

    def set_state(self, state_key: str) -> None:
        if state_key in DROP_STATES:
            self._state_key = state_key
            self._draw()

    def glide_to(self, target_x: int, target_y: int) -> None:
        """Smoothly glide The Drop near an active target coordinate."""
        dst_x = max(8, target_x - self.size - 10)
        dst_y = max(8, target_y - self.size // 2)
        cur_x, cur_y = self.winfo_x(), self.winfo_y()
        steps = 8
        for i in range(1, steps + 1):
            nx = int(cur_x + (dst_x - cur_x) * (i / steps))
            ny = int(cur_y + (dst_y - cur_y) * (i / steps))
            self.after(i * 18, lambda x=nx, y=ny: self.geometry(f"+{x}+{y}"))

    def return_home(self) -> None:
        self.glide_to(self._home_pos[0] + self.size + 10, self._home_pos[1] + self.size // 2)

    def _draw(self) -> None:
        self.canvas.delete("all")
        color, _ = DROP_STATES.get(self._state_key, DROP_STATES["idle"])
        cx = cy = self.size // 2

        if self._state_key in ("listening", "thinking", "working", "starting"):
            grow = 3 if (self._pulse_phase % 2 == 0) else 7
            self.canvas.create_oval(
                cx - 20 - grow, cy - 20 - grow, cx + 20 + grow, cy + 20 + grow,
                outline=color, width=2,
            )

        self.canvas.create_oval(cx - 20, cy - 18, cx + 20, cy + 22, fill="#090B0E", outline="")
        self.canvas.create_oval(cx - 19, cy - 19, cx + 19, cy + 19, fill=color, outline="#FFFFFF", width=1.6)
        self.canvas.create_oval(cx - 10, cy - 12, cx - 2, cy - 4, fill="#FFF0E3", outline="")

    def _animate(self) -> None:
        self._pulse_phase = (self._pulse_phase + 1) % 20
        if self._state_key in ("listening", "thinking", "working", "starting"):
            self._draw()
        self.after(320, self._animate)

    def _on_press(self, event) -> None:
        self._drag_start = (event.x, event.y)
        self._moved = False

    def _on_drag(self, event) -> None:
        dx = event.x - self._drag_start[0]
        dy = event.y - self._drag_start[1]
        if abs(dx) > 4 or abs(dy) > 4:
            self._moved = True
        x = self.winfo_x() + dx
        y = self.winfo_y() + dy
        self._home_pos = (x, y)
        self.geometry(f"+{x}+{y}")

    def _on_release(self, _event) -> None:
        if not self._moved:
            self.on_toggle_popover()


# ---------------------------------------------------------------------------
# Main Popover Application
# ---------------------------------------------------------------------------
class FreefallDesktopApp:
    def __init__(self) -> None:
        self.settings = load_settings()
        self.brain_proc: subprocess.Popen | None = None
        self.client_proc: subprocess.Popen | None = None
        self.mcp_proc: subprocess.Popen | None = None
        self.log_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self.tray_icon = None
        self._last_esc_time = 0.0
        self._listening = False

        self.root = tk.Tk()
        self.root.title("Freefall for Windows")
        self.root.configure(bg=COLORS["bg"])
        self.root.geometry("460x660")
        self.root.minsize(430, 580)
        self.root.attributes("-topmost", True)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_button)

        self._position_near_tray()
        self._configure_styles()
        self._build_ui()

        self.overlay = ScreenHighlightOverlay(self.root)
        self.drop = DropCompanion(self.root, self.toggle_window)

        self.root.bind("<Escape>", self._on_escape_pressed)

        if HAS_TRAY:
            threading.Thread(target=self._start_tray, daemon=True).start()

        self.root.after(100, self._drain_logs)
        self.root.after(250, self._initial_startup)

    def _position_near_tray(self) -> None:
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        w, h = 460, 660
        self.root.geometry(f"{w}x{h}+{max(20, sw - w - 24)}+{max(20, sh - h - 72)}")

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TNotebook", background=COLORS["bg"], borderwidth=0)
        style.configure(
            "TNotebook.Tab",
            background=COLORS["surface"],
            foreground=COLORS["muted"],
            padding=(12, 7),
            borderwidth=0,
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", COLORS["surface_alt"])],
            foreground=[("selected", COLORS["text"])],
        )
        style.configure(
            "TCombobox",
            fieldbackground=COLORS["surface_alt"],
            background=COLORS["surface_alt"],
            foreground=COLORS["text"],
            arrowcolor=COLORS["text"],
            borderwidth=0,
        )

    def _build_ui(self) -> None:
        # Header
        header = tk.Frame(self.root, bg=COLORS["surface"], padx=14, pady=12)
        header.pack(fill="x")

        title_row = tk.Frame(header, bg=COLORS["surface"])
        title_row.pack(fill="x")

        tk.Label(title_row, text="●", fg=COLORS["accent"], bg=COLORS["surface"], font=("Segoe UI", 14)).pack(
            side="left", padx=(0, 6)
        )
        tk.Label(title_row, text="Freefall", fg=COLORS["text"], bg=COLORS["surface"], font=("Segoe UI", 13, "bold")).pack(
            side="left"
        )
        tk.Label(
            title_row, text="Windows · v0.3", fg=COLORS["muted"], bg=COLORS["surface"], font=("Segoe UI", 8)
        ).pack(side="left", padx=(8, 0), pady=(3, 0))

        self.status_badge = tk.Label(
            title_row, text="Idle", fg=COLORS["accent"], bg=COLORS["surface_alt"],
            font=("Segoe UI", 8, "bold"), padx=8, pady=3,
        )
        self.status_badge.pack(side="right")

        # Brain status bar
        brain_bar = tk.Frame(self.root, bg=COLORS["bg"], padx=14, pady=7)
        brain_bar.pack(fill="x")

        self.brain_dot = tk.Label(brain_bar, text="●", fg=COLORS["muted"], bg=COLORS["bg"], font=("Segoe UI", 10))
        self.brain_dot.pack(side="left")

        self.brain_status_lbl = tk.Label(
            brain_bar, text="Brain: Stopped", fg=COLORS["muted"], bg=COLORS["bg"], font=("Segoe UI", 9)
        )
        self.brain_status_lbl.pack(side="left", padx=(4, 0))

        self.brain_btn = tk.Button(
            brain_bar, text="Start Brain", command=self.toggle_brain,
            bg=COLORS["surface_alt"], fg=COLORS["text"], relief="flat",
            font=("Segoe UI", 8, "bold"), padx=10, pady=3, cursor="hand2",
        )
        self.brain_btn.pack(side="right")

        # Tabs
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        self.tab_control = tk.Frame(self.notebook, bg=COLORS["bg"])
        self.tab_settings = tk.Frame(self.notebook, bg=COLORS["bg"])
        self.tab_tools = tk.Frame(self.notebook, bg=COLORS["bg"])

        self.notebook.add(self.tab_control, text="  Control  ")
        self.notebook.add(self.tab_settings, text="  Settings  ")
        self.notebook.add(self.tab_tools, text="  MCP & Doctor  ")

        self._build_control_tab()
        self._build_settings_tab()
        self._build_tools_tab()

    def _build_control_tab(self) -> None:
        pad = tk.Frame(self.tab_control, bg=COLORS["bg"], padx=6, pady=10)
        pad.pack(fill="both", expand=True)

        # Prompt + Mic header
        top_row = tk.Frame(pad, bg=COLORS["bg"])
        top_row.pack(fill="x", pady=(0, 5))

        tk.Label(
            top_row, text="Talk or type what Freefall should do",
            fg=COLORS["muted"], bg=COLORS["bg"], font=("Segoe UI", 9, "bold"),
        ).pack(side="left")

        self.mic_btn = tk.Button(
            top_row,
            text="🎤 Voice" if HAS_VOICE else "🎤 Voice (setup)",
            command=self.trigger_voice_input,
            bg=COLORS["surface_alt"],
            fg=COLORS["text"],
            activebackground=COLORS["accent"],
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=9,
            pady=2,
            cursor="hand2",
        )
        self.mic_btn.pack(side="right")

        self.prompt_box = tk.Text(
            pad, height=3, bg=COLORS["surface"], fg=COLORS["text"],
            insertbackground=COLORS["text"], relief="flat",
            font=("Segoe UI", 10), wrap="word", padx=10, pady=8,
        )
        self.prompt_box.pack(fill="x")
        self.prompt_box.bind("<Return>", self._on_enter_key)
        self.prompt_box.bind("<Shift-Return>", lambda _e: None)

        # Mode switcher
        tk.Label(pad, text="Mode", fg=COLORS["muted"], bg=COLORS["bg"], font=("Segoe UI", 9, "bold")).pack(
            anchor="w", pady=(10, 4)
        )
        mode_row = tk.Frame(pad, bg=COLORS["surface"], padx=4, pady=4)
        mode_row.pack(fill="x")

        self.mode_var = tk.StringVar(value=self.settings.get("mode", "dry-run"))
        self.mode_buttons: dict[str, tk.Button] = {}
        for key, label, _desc in MODES:
            btn = tk.Button(
                mode_row, text=label, command=lambda k=key: self._select_mode(k),
                relief="flat", font=("Segoe UI", 9, "bold"), pady=5, cursor="hand2",
            )
            btn.pack(side="left", fill="x", expand=True, padx=2)
            self.mode_buttons[key] = btn

        self.mode_desc_lbl = tk.Label(
            pad, text="", fg=COLORS["muted"], bg=COLORS["bg"],
            font=("Segoe UI", 8), anchor="w", justify="left",
        )
        self.mode_desc_lbl.pack(fill="x", pady=(4, 0))
        self._refresh_mode_buttons()

        # Private Mode running-app picker
        priv_hdr = tk.Frame(pad, bg=COLORS["bg"])
        priv_hdr.pack(fill="x", pady=(10, 3))
        tk.Label(
            priv_hdr, text="Private Mode (limit to 1 app, optional):",
            fg=COLORS["muted"], bg=COLORS["bg"], font=("Segoe UI", 8, "bold"),
        ).pack(side="left")

        tk.Button(
            priv_hdr, text="Refresh Apps", command=self._refresh_apps_list,
            bg=COLORS["bg"], fg=COLORS["info"], relief="flat",
            font=("Segoe UI", 8), cursor="hand2",
        ).pack(side="right")

        self.private_var = tk.StringVar(value=self.settings.get("private_app", ""))
        self.private_combo = ttk.Combobox(
            pad, textvariable=self.private_var, values=list_running_windows_apps()
        )
        self.private_combo.pack(fill="x", ipady=3)

        # Action Buttons
        btn_row = tk.Frame(pad, bg=COLORS["bg"])
        btn_row.pack(fill="x", pady=(12, 0))

        self.run_btn = tk.Button(
            btn_row, text="Run Task", command=self.run_task,
            bg=COLORS["accent"], fg="#FFFFFF", activebackground=COLORS["accent_hover"],
            relief="flat", font=("Segoe UI", 10, "bold"), pady=8, cursor="hand2",
        )
        self.run_btn.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.stop_btn = tk.Button(
            btn_row, text="Stop (Esc×2)", command=self.stop_task,
            bg=COLORS["surface_alt"], fg=COLORS["text"], activebackground=COLORS["danger"],
            relief="flat", font=("Segoe UI", 9, "bold"), padx=12, pady=8, cursor="hand2",
        )
        self.stop_btn.pack(side="right")

        # Live Activity Log
        log_hdr = tk.Frame(pad, bg=COLORS["bg"])
        log_hdr.pack(fill="x", pady=(12, 4))
        tk.Label(log_hdr, text="Live Activity", fg=COLORS["muted"], bg=COLORS["bg"], font=("Segoe UI", 9, "bold")).pack(
            side="left"
        )
        tk.Button(
            log_hdr, text="Clear Overlay", command=lambda: self.overlay.clear(),
            bg=COLORS["bg"], fg=COLORS["muted"], relief="flat", font=("Segoe UI", 8), cursor="hand2",
        ).pack(side="right", padx=(6, 0))
        tk.Button(
            log_hdr, text="Clear Log", command=self._clear_log,
            bg=COLORS["bg"], fg=COLORS["muted"], relief="flat", font=("Segoe UI", 8), cursor="hand2",
        ).pack(side="right")

        self.log_text = tk.Text(
            pad, bg=COLORS["surface"], fg=COLORS["text"], relief="flat",
            font=("Consolas", 8), wrap="word", state="disabled", padx=8, pady=8,
        )
        self.log_text.pack(fill="both", expand=True)
        self.log_text.tag_configure("brain", foreground=COLORS["info"])
        self.log_text.tag_configure("client", foreground=COLORS["text"])
        self.log_text.tag_configure("error", foreground=COLORS["danger"])
        self.log_text.tag_configure("ok", foreground=COLORS["success"])
        self.log_text.tag_configure("sys", foreground=COLORS["muted"])

    def _build_settings_tab(self) -> None:
        canvas = tk.Canvas(self.tab_settings, bg=COLORS["bg"], highlightthickness=0)
        scrollbar = ttk.Scrollbar(self.tab_settings, orient="vertical", command=canvas.yview)
        body = tk.Frame(canvas, bg=COLORS["bg"], padx=6, pady=10)

        body.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=body, anchor="nw", width=412)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        def add_label(text: str) -> None:
            tk.Label(body, text=text, fg=COLORS["muted"], bg=COLORS["bg"], font=("Segoe UI", 8, "bold")).pack(
                anchor="w", pady=(8, 2)
            )

        add_label("Planner Provider (provider:model)")
        self.provider_var = tk.StringVar(value=self.settings.get("provider", "fake:demo"))
        ttk.Combobox(body, textvariable=self.provider_var, values=PROVIDER_PRESETS).pack(fill="x", ipady=3)

        add_label("Decision Model (--decider)")
        self.decider_var = tk.StringVar(value=self.settings.get("decider", "local"))
        ttk.Combobox(body, textvariable=self.decider_var, values=DECIDER_PRESETS).pack(fill="x", ipady=3)

        for env_key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"):
            add_label(env_key)
            var = tk.StringVar(value=self.settings.get(env_key, ""))
            setattr(self, f"{env_key.lower()}_var", var)
            tk.Entry(
                body, textvariable=var, show="*", bg=COLORS["surface"],
                fg=COLORS["text"], insertbackground=COLORS["text"], relief="flat",
            ).pack(fill="x", ipady=5)

        add_label("freefall-brain.cmd path")
        self.brain_path_var = tk.StringVar(value=self.settings.get("brain_path", ""))
        self._path_picker(body, self.brain_path_var)

        add_label("freefall-windows.exe path")
        self.client_path_var = tk.StringVar(value=self.settings.get("client_path", ""))
        self._path_picker(body, self.client_path_var)

        add_label("freefall.cmd path (for Doctor / MCP)")
        self.cli_path_var = tk.StringVar(value=self.settings.get("cli_path", ""))
        self._path_picker(body, self.cli_path_var)

        self.autostart_var = tk.BooleanVar(value=self.settings.get("auto_start_brain", True))
        tk.Checkbutton(
            body, text="Auto-start Freefall brain on launch", variable=self.autostart_var,
            bg=COLORS["bg"], fg=COLORS["text"], selectcolor=COLORS["surface"],
            activebackground=COLORS["bg"], activeforeground=COLORS["text"], font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(8, 2))

        self.overlay_var = tk.BooleanVar(value=self.settings.get("show_overlay", True))
        tk.Checkbutton(
            body, text="Show on-screen target highlights & Drop glide", variable=self.overlay_var,
            bg=COLORS["bg"], fg=COLORS["text"], selectcolor=COLORS["surface"],
            activebackground=COLORS["bg"], activeforeground=COLORS["text"], font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(2, 6))

        btn_bar = tk.Frame(body, bg=COLORS["bg"])
        btn_bar.pack(fill="x", pady=(6, 6))

        tk.Button(
            btn_bar, text="Save & Restart Brain", command=self.save_and_restart,
            bg=COLORS["accent"], fg="#FFFFFF", relief="flat",
            font=("Segoe UI", 9, "bold"), pady=7, cursor="hand2",
        ).pack(side="left", fill="x", expand=True, padx=(0, 6))

        tk.Button(
            btn_bar, text="Open config.toml", command=self.open_config_toml,
            bg=COLORS["surface_alt"], fg=COLORS["text"], relief="flat",
            font=("Segoe UI", 9), padx=10, pady=7, cursor="hand2",
        ).pack(side="right")

        tk.Button(
            body, text="Quit Freefall Desktop", command=self.quit_app,
            bg=COLORS["surface"], fg=COLORS["danger"], relief="flat",
            font=("Segoe UI", 9, "bold"), pady=6, cursor="hand2",
        ).pack(fill="x", pady=(4, 14))

    def _build_tools_tab(self) -> None:
        pad = tk.Frame(self.tab_tools, bg=COLORS["bg"], padx=8, pady=12)
        pad.pack(fill="both", expand=True)

        tk.Label(
            pad, text="Freefall Doctor & Diagnostics", fg=COLORS["text"],
            bg=COLORS["bg"], font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w")
        tk.Label(
            pad, text="Checks permissions, API keys, and Windows client setup.",
            fg=COLORS["muted"], bg=COLORS["bg"], font=("Segoe UI", 8),
        ).pack(anchor="w", pady=(2, 8))

        doc_row = tk.Frame(pad, bg=COLORS["bg"])
        doc_row.pack(fill="x")
        tk.Button(
            doc_row, text="Verify Install Files", command=self.check_install,
            bg=COLORS["surface_alt"], fg=COLORS["text"], relief="flat",
            font=("Segoe UI", 9, "bold"), pady=7, cursor="hand2",
        ).pack(side="left", fill="x", expand=True, padx=(0, 6))
        tk.Button(
            doc_row, text="Run freefall doctor", command=self.run_doctor,
            bg=COLORS["accent"], fg="#FFFFFF", relief="flat",
            font=("Segoe UI", 9, "bold"), pady=7, cursor="hand2",
        ).pack(side="right", fill="x", expand=True)

        tk.Label(
            pad, text="MCP Server (Claude Code / Cursor / Codex)", fg=COLORS["text"],
            bg=COLORS["bg"], font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w", pady=(18, 2))
        tk.Label(
            pad, text="Expose your Freefall desktop agent over local HTTP MCP (127.0.0.1).",
            fg=COLORS["muted"], bg=COLORS["bg"], font=("Segoe UI", 8),
        ).pack(anchor="w", pady=(0, 8))

        mcp_row = tk.Frame(pad, bg=COLORS["bg"])
        mcp_row.pack(fill="x")
        self.mcp_port_var = tk.StringVar(value=self.settings.get("mcp_port", "8766"))
        tk.Label(mcp_row, text="Port:", fg=COLORS["muted"], bg=COLORS["bg"], font=("Segoe UI", 9)).pack(side="left")
        tk.Entry(
            mcp_row, textvariable=self.mcp_port_var, width=8, bg=COLORS["surface"],
            fg=COLORS["text"], insertbackground=COLORS["text"], relief="flat",
        ).pack(side="left", padx=6, ipady=4)

        self.mcp_btn = tk.Button(
            mcp_row, text="Start MCP Server", command=self.toggle_mcp,
            bg=COLORS["surface_alt"], fg=COLORS["text"], relief="flat",
            font=("Segoe UI", 9, "bold"), padx=12, pady=5, cursor="hand2",
        )
        self.mcp_btn.pack(side="right")

        self.tools_log = tk.Text(
            pad, bg=COLORS["surface"], fg=COLORS["text"], relief="flat",
            font=("Consolas", 8), wrap="word", state="disabled", padx=8, pady=8,
        )
        self.tools_log.pack(fill="both", expand=True, pady=(14, 0))

    def _path_picker(self, parent: tk.Frame, var: tk.StringVar) -> None:
        row = tk.Frame(parent, bg=COLORS["bg"])
        row.pack(fill="x")
        tk.Entry(
            row, textvariable=var, bg=COLORS["surface"], fg=COLORS["text"],
            insertbackground=COLORS["text"], relief="flat", font=("Consolas", 8),
        ).pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 4))
        tk.Button(
            row, text="...", command=lambda: self._browse_file(var),
            bg=COLORS["surface_alt"], fg=COLORS["text"], relief="flat", width=3, cursor="hand2",
        ).pack(side="right", ipady=2)

    def _browse_file(self, var: tk.StringVar) -> None:
        chosen = filedialog.askopenfilename(title="Select Freefall file")
        if chosen:
            var.set(chosen)

    # -----------------------------------------------------------------------
    # Voice Input (Push-to-Talk)
    # -----------------------------------------------------------------------
    def trigger_voice_input(self) -> None:
        if not HAS_VOICE:
            messagebox.showinfo(
                "Enable Voice Input",
                "To enable microphone push-to-talk, install:\n\n"
                "pip install SpeechRecognition pyaudio\n\n"
                "Then relaunch Freefall Desktop.",
            )
            return
        if self._listening:
            return
        self._listening = True
        self.set_app_state("listening")
        self.mic_btn.configure(text="🔴 Listening...", bg=COLORS["danger"])
        self.log("[VOICE] Listening for your command...", "sys")
        threading.Thread(target=self._record_and_transcribe, daemon=True).start()

    def _record_and_transcribe(self) -> None:
        try:
            rec = sr.Recognizer()
            with sr.Microphone() as source:
                rec.adjust_for_ambient_noise(source, duration=0.3)
                audio = rec.listen(source, timeout=6, phrase_time_limit=12)
            text = rec.recognize_google(audio)
            self.root.after(0, lambda t=text: self._on_voice_text(t))
        except Exception as exc:
            self.log(f"[VOICE] Could not transcribe: {exc}", "error")
            self.root.after(0, self._reset_mic_ui)

    def _on_voice_text(self, text: str) -> None:
        self._reset_mic_ui()
        self.prompt_box.delete("1.0", "end")
        self.prompt_box.insert("1.0", text)
        self.log(f"[VOICE] Heard: {text}", "ok")
        self.run_task()

    def _reset_mic_ui(self) -> None:
        self._listening = False
        self.mic_btn.configure(text="🎤 Voice", bg=COLORS["surface_alt"])
        self.set_app_state("idle")

    # -----------------------------------------------------------------------
    # UI Helpers
    # -----------------------------------------------------------------------
    def _refresh_apps_list(self) -> None:
        self.private_combo.configure(values=list_running_windows_apps())
        self.log("[APPS] Refreshed running Windows apps list.", "sys")

    def _select_mode(self, mode_key: str) -> None:
        self.mode_var.set(mode_key)
        self.settings["mode"] = mode_key
        save_settings(self.settings)
        self._refresh_mode_buttons()

    def _refresh_mode_buttons(self) -> None:
        current = self.mode_var.get()
        for key, _label, desc in MODES:
            btn = self.mode_buttons[key]
            if key == current:
                bg = COLORS["danger"] if key == "drive" else COLORS["accent"]
                btn.configure(bg=bg, fg="#FFFFFF")
                self.mode_desc_lbl.configure(
                    text=desc, fg=COLORS["warn"] if key == "drive" else COLORS["muted"]
                )
            else:
                btn.configure(bg=COLORS["surface"], fg=COLORS["muted"])

    def set_app_state(self, state_key: str) -> None:
        color, label = DROP_STATES.get(state_key, DROP_STATES["idle"])
        self.status_badge.configure(text=label, fg=color)
        self.drop.set_state(state_key)

    def log(self, msg: str, tag: str = "sys") -> None:
        self.log_queue.put((msg, tag))

    def _append_tools_log(self, text: str) -> None:
        self.tools_log.configure(state="normal")
        self.tools_log.insert("end", text.rstrip() + "\n")
        self.tools_log.see("end")
        self.tools_log.configure(state="disabled")

    def _drain_logs(self) -> None:
        while not self.log_queue.empty():
            msg, tag = self.log_queue.get_nowait()
            self.log_text.configure(state="normal")
            self.log_text.insert("end", msg.rstrip() + "\n", tag)
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        self.root.after(100, self._drain_logs)

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _on_enter_key(self, _event) -> str:
        self.run_task()
        return "break"

    def _on_escape_pressed(self, _event) -> None:
        self.overlay.clear()
        now = time.monotonic()
        if now - self._last_esc_time <= 1.0:
            self.stop_task()
        self._last_esc_time = now

    # -----------------------------------------------------------------------
    # Process Management (Brain, Client, Doctor, MCP)
    # -----------------------------------------------------------------------
    def _build_env(self) -> dict[str, str]:
        env = os.environ.copy()
        for key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"):
            val = self.settings.get(key, "").strip()
            if val:
                env[key] = val
        return env

    def _initial_startup(self) -> None:
        if self.check_install(silent=True) and self.settings.get("auto_start_brain", True):
            self.start_brain()

    def check_install(self, silent: bool = False) -> bool:
        brain = Path(self.brain_path_var.get().strip())
        client = Path(self.client_path_var.get().strip())
        if brain.exists() and client.exists():
            self.log("[OK] Freefall v0.3.0 brain & Windows client detected.", "ok")
            if not silent:
                messagebox.showinfo("Freefall Verified", f"Found:\n• {brain}\n• {client}")
            return True
        msg = f"Missing files:\n• Brain: {brain} ({'OK' if brain.exists() else 'NOT FOUND'})\n• Client: {client} ({'OK' if client.exists() else 'NOT FOUND'})"
        self.log(msg, "error")
        if not silent:
            messagebox.showwarning("Freefall Files Missing", msg)
        return False

    def is_brain_running(self) -> bool:
        return self.brain_proc is not None and self.brain_proc.poll() is None

    def toggle_brain(self) -> None:
        if self.is_brain_running():
            self.stop_brain()
        else:
            self.start_brain()

    def start_brain(self) -> None:
        if self.is_brain_running():
            return
        brain_path = self.settings.get("brain_path", "").strip()
        if not Path(brain_path).exists():
            self.log(f"[ERROR] Brain not found: {brain_path}", "error")
            self.set_app_state("error")
            return

        provider = self.settings.get("provider", "fake:demo").strip() or "fake:demo"
        decider = self.settings.get("decider", "local").strip() or "local"
        cmd = [brain_path, "--provider", provider, "--decider", decider]
        self.log(f"[BRAIN] Starting ({provider}, decider={decider})...", "brain")
        self.set_app_state("starting")

        try:
            self.brain_proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, env=self._build_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:
            self.log(f"[ERROR] Failed to start brain: {exc}", "error")
            self.set_app_state("error")
            return

        self.brain_dot.configure(fg=COLORS["success"])
        self.brain_status_lbl.configure(text=f"Brain: Running ({provider})", fg=COLORS["text"])
        self.brain_btn.configure(text="Stop Brain")
        self.set_app_state("idle")
        threading.Thread(
            target=self._stream_output, args=(self.brain_proc, "brain", True), daemon=True
        ).start()

    def stop_brain(self) -> None:
        if self.brain_proc is not None:
            terminate_process_tree(self.brain_proc)
            self.brain_proc = None
        self.brain_dot.configure(fg=COLORS["muted"])
        self.brain_status_lbl.configure(text="Brain: Stopped", fg=COLORS["muted"])
        self.brain_btn.configure(text="Start Brain")
        self.log("[BRAIN] Stopped.", "sys")

    def run_task(self) -> None:
        prompt = self.prompt_box.get("1.0", "end").strip()
        if not prompt:
            return
        client_path = self.settings.get("client_path", "").strip()
        if not Path(client_path).exists():
            self.log(f"[ERROR] Client not found: {client_path}", "error")
            self.set_app_state("error")
            return

        if not self.is_brain_running():
            self.start_brain()
        if self.client_proc is not None and self.client_proc.poll() is None:
            self.stop_task()

        mode = self.mode_var.get()
        private_app = self.private_var.get().strip()
        self.settings["private_app"] = private_app
        save_settings(self.settings)

        cmd = [client_path, "--mode", mode]
        if private_app:
            cmd.extend(["--private", private_app])
        cmd.extend(["--text", prompt])

        self.log(f"\n> [{mode}] {prompt}", "ok")
        self.set_app_state("thinking")
        self.run_btn.configure(state="disabled", text="Running...")

        try:
            self.client_proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, env=self._build_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:
            self.log(f"[ERROR] Failed to launch client: {exc}", "error")
            self.set_app_state("error")
            self.run_btn.configure(state="normal", text="Run Task")
            return

        threading.Thread(
            target=self._stream_output, args=(self.client_proc, "client", False), daemon=True
        ).start()

    def stop_task(self) -> None:
        self.overlay.clear()
        if self.client_proc is not None and self.client_proc.poll() is None:
            terminate_process_tree(self.client_proc)
            self.client_proc = None
            self.log("[STOP] Task stopped.", "error")
        self.run_btn.configure(state="normal", text="Run Task")
        self.set_app_state("idle")
        self.drop.return_home()

    def _stream_output(self, proc: subprocess.Popen, tag: str, is_brain: bool) -> None:
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    clean = line.rstrip()
                    if not clean:
                        continue
                    self.log(clean, tag)
                    if not is_brain:
                        low = clean.lower()
                        if any(k in low for k in ("click", "type", "press", "scroll")):
                            self.root.after(0, lambda: self.set_app_state("working"))
                        elif "paused" in low or "confirm" in low:
                            self.root.after(0, lambda: self.set_app_state("paused"))
                        # Parse coordinates to draw Windows Guide/Dry-run overlay + glide Drop
                        if self.settings.get("show_overlay", True):
                            m = COORD_RE.search(clean)
                            if m:
                                x, y = int(m.group(1)), int(m.group(2))
                                self.root.after(0, lambda xx=x, yy=y, lbl=clean: self._show_visual_target(xx, yy, lbl))
            rc = proc.wait()
        except Exception as exc:
            self.log(f"[ERROR] Stream error: {exc}", "error")
            rc = 1

        if is_brain:
            self.root.after(0, self._on_brain_exit, rc)
        else:
            self.root.after(0, self._on_client_exit, rc)

    def _show_visual_target(self, x: int, y: int, label: str) -> None:
        self.overlay.show_target(x, y, label=label)
        self.drop.glide_to(x, y)

    def _on_brain_exit(self, rc: int) -> None:
        if self.brain_proc is not None and self.brain_proc.poll() is not None:
            self.brain_dot.configure(fg=COLORS["muted"])
            self.brain_status_lbl.configure(text=f"Brain: Exited ({rc})", fg=COLORS["muted"])
            self.brain_btn.configure(text="Start Brain")

    def _on_client_exit(self, rc: int) -> None:
        self.run_btn.configure(state="normal", text="Run Task")
        if rc == 0:
            self.set_app_state("done")
            self.root.after(2200, lambda: (self.set_app_state("idle"), self.drop.return_home()))
        else:
            self.log(f"[EXIT] Client exited with code {rc}.", "error")
            self.set_app_state("error")

    def run_doctor(self) -> None:
        cli = self.settings.get("cli_path", "").strip()
        if not Path(cli).exists():
            self._append_tools_log(f"[ERROR] freefall.cmd not found at: {cli}")
            return
        self._append_tools_log("> freefall doctor")

        def worker() -> None:
            try:
                res = subprocess.run(
                    [cli, "doctor"], capture_output=True, text=True,
                    env=self._build_env(),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=20,
                )
                out = (res.stdout or "") + (res.stderr or "")
                self.root.after(0, lambda: self._append_tools_log(out or f"Exited {res.returncode}"))
            except Exception as exc:
                self.root.after(0, lambda: self._append_tools_log(f"[ERROR] {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def toggle_mcp(self) -> None:
        if self.mcp_proc is not None and self.mcp_proc.poll() is None:
            terminate_process_tree(self.mcp_proc)
            self.mcp_proc = None
            self.mcp_btn.configure(text="Start MCP Server", bg=COLORS["surface_alt"])
            self._append_tools_log("[MCP] Stopped.")
            return

        cli = self.settings.get("cli_path", "").strip()
        if not Path(cli).exists():
            self._append_tools_log(f"[ERROR] freefall.cmd not found at: {cli}")
            return
        port = self.mcp_port_var.get().strip() or "8766"
        self.settings["mcp_port"] = port
        save_settings(self.settings)

        cmd = [cli, "mcp", "--http", f"127.0.0.1:{port}"]
        self._append_tools_log(f"[MCP] Starting on http://127.0.0.1:{port}/mcp ...")
        try:
            self.mcp_proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, env=self._build_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.mcp_btn.configure(text="Stop MCP Server", bg=COLORS["danger"])
            threading.Thread(target=self._stream_mcp, args=(self.mcp_proc,), daemon=True).start()
        except Exception as exc:
            self._append_tools_log(f"[ERROR] MCP start failed: {exc}")

    def _stream_mcp(self, proc: subprocess.Popen) -> None:
        if proc.stdout is not None:
            for line in proc.stdout:
                self.root.after(0, lambda ln=line: self._append_tools_log(ln))
        proc.wait()
        self.root.after(0, lambda: self.mcp_btn.configure(text="Start MCP Server", bg=COLORS["surface_alt"]))

    def open_config_toml(self) -> None:
        cfg = get_freefall_toml_path()
        if not cfg.exists():
            cfg.write_text('# Freefall configuration\n# stt_language = "en"\n', encoding="utf-8")
        if os.name == "nt":
            os.startfile(str(cfg))  # type: ignore[attr-defined]
        else:
            messagebox.showinfo("config.toml", str(cfg))

    def save_and_restart(self) -> None:
        self.settings.update(
            {
                "provider": self.provider_var.get().strip() or "fake:demo",
                "decider": self.decider_var.get().strip() or "local",
                "brain_path": self.brain_path_var.get().strip(),
                "client_path": self.client_path_var.get().strip(),
                "cli_path": self.cli_path_var.get().strip(),
                "auto_start_brain": self.autostart_var.get(),
                "show_overlay": self.overlay_var.get(),
                "GEMINI_API_KEY": self.gemini_api_key_var.get().strip(),
                "OPENAI_API_KEY": self.openai_api_key_var.get().strip(),
                "ANTHROPIC_API_KEY": self.anthropic_api_key_var.get().strip(),
                "OPENROUTER_API_KEY": self.openrouter_api_key_var.get().strip(),
            }
        )
        save_settings(self.settings)
        self.log("[SETTINGS] Saved. Restarting brain...", "sys")
        self.stop_brain()
        self.start_brain()
        self.notebook.select(self.tab_control)

    def toggle_window(self) -> None:
        if self.root.state() == "withdrawn":
            self.root.deiconify()
            self.root.lift()
            self.prompt_box.focus_set()
        else:
            self.root.withdraw()

    def _on_close_button(self) -> None:
        self.root.withdraw()

    def _start_tray(self) -> None:
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse((8, 8, 56, 56), fill=(255, 122, 47, 255), outline=(255, 255, 255, 255), width=3)
        menu = pystray.Menu(
            pystray.MenuItem("Open Freefall", lambda _i, _m: self.root.after(0, self.toggle_window)),
            pystray.MenuItem("Voice Command", lambda _i, _m: self.root.after(0, self.trigger_voice_input)),
            pystray.MenuItem("Stop Task", lambda _i, _m: self.root.after(0, self.stop_task)),
            pystray.MenuItem("Quit", lambda _i, _m: self.root.after(0, self.quit_app)),
        )
        self.tray_icon = pystray.Icon("freefall_desktop", img, "Freefall Desktop", menu)
        self.tray_icon.run()

    def quit_app(self) -> None:
        self.stop_task()
        self.stop_brain()
        if self.mcp_proc is not None:
            terminate_process_tree(self.mcp_proc)
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    FreefallDesktopApp().run()
