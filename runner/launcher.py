#!/usr/bin/env python3
"""netWAR Revival Launcher — Cross-platform CLI & Tkinter GUI.

Manages user-supplied game extraction, zero-sudo WinSock redirection,
cnc-ddraw integration, embedded local Revival Server, Wine virtual desktop
window framing, and top-level crash monitoring.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

RUNNER_DIR = Path(__file__).resolve().parent


def resolve_resources_root() -> Path:
    """Return the root directory containing server/, shim/, runner/, ddraw/, and optional wine/."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    if (RUNNER_DIR.parent / "server").is_dir():
        return RUNNER_DIR.parent
    return RUNNER_DIR.parent


RESOURCES_ROOT = resolve_resources_root()
SERVER_DIR = RESOURCES_ROOT / "server"
SHIM_DLL = RESOURCES_ROOT / "shim" / "wsock32.dll"
DDRAW_DIR = RESOURCES_ROOT / "ddraw"

sys.path.insert(0, str(RUNNER_DIR))
sys.path.insert(0, str(SERVER_DIR))

from extractor import ExtractionError, extract_game, is_valid_game_dir  # noqa: E402

HELP_TEXT = """\
netWAR (1997) Controls & Lobby Guide

MOVEMENT & COMBAT
  Arrow Keys (or Numpad, Num Lock off) : Move / Swim / Drive / Fly
  Space / Command (⌘) / Control (Ctrl) : Fire Primary Weapon (Forward)
                                         (Space & ⌘ avoid macOS Exposé on Ctrl+Up)
  Option / Alt                         : Fire Secondary / Exit Vehicle / Dive
  Shift                                : Sprint (temporary speed burst)
  Esc                                  : Exit match or return to Lobby

HUD, CHAT & AUDIO
  F1   : Toggle Key Help Overlay       F6   : Select Team-Only Chat
  F2   : Toggle Map / Rankings         F7   : Whisper Target (Next)
  F3   : Toggle Status Bar             F8   : Whisper Target (Previous)
  F4   : Toggle Big Chat Overlay       F9   : Music Volume (then Up/Down)
  F5   : Select Broadcast Chat         F10  : Sound Volume (then Up/Down)
  Ctrl+Home : Save Screenshot (.pcx)

NOTES ON 1997 LOBBY BUTTONS
  • PLAY GAME      : Working (Basic Training, Mayhem, Deathmatch, Teams)
  • CHAT CHANNELS  : Working (IRC / MIC channels)
  • TOP SCORES     : Working (shows Revival Server rankings)
  • FIND / OPTIONS / TOURNEY PLAY : Unfinished placeholders in the 1997 retail
    client ("Currently unavailable. Coming soon"). Clicking Find/Options
    repeatedly can crash the original NetWarApp.exe binary.
  • HELP           : Built-in WinHelp requires 1997 Inetwh32.dll, which fails
    under Wine; use this Controls & Help window instead.
"""


def get_app_data_dir() -> Path:
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library" / "Application Support" / "netWAR-Revival"
    if system == "Windows":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        return base / "netWAR-Revival"
    return Path.home() / ".local" / "share" / "netwar-revival"


MAX_BOTS = 8
BOT_SKILLS = ("mixed", "rookie", "regular", "veteran")
BOT_SKILL_HELP = {
    "mixed": "Mixed: a blend of rookie, regular and veteran bots (recommended)",
    "rookie": "Rookie: slow to react, poor aim, long pauses between bursts",
    "regular": "Regular: average reaction time and aim",
    "veteran": "Veteran: fast reactions, accurate, relentless",
}
DEFAULT_CONFIG = {"mode": "solo", "remote_ip": "127.0.0.1", "bots": 5, "bot_skill": "mixed",
                  "entry_exe": "NetWarApp.exe"}


def normalize_bots(value, default: int = DEFAULT_CONFIG["bots"]) -> int:
    """Clamp a user-supplied bot count to 0..MAX_BOTS (bad input falls back to the default)."""
    try:
        return max(0, min(MAX_BOTS, int(str(value).strip())))
    except (TypeError, ValueError):
        return default


def normalize_skill(value, default: str = "mixed") -> str:
    v = str(value).strip().lower() if value is not None else ""
    return v if v in BOT_SKILLS else default


def resolve_bot_settings(cli_bots, cli_skill, cfg: dict) -> tuple[int, str]:
    """Precedence: command-line flag > saved launcher config > built-in default."""
    bots = normalize_bots(cli_bots if cli_bots is not None else cfg.get("bots", DEFAULT_CONFIG["bots"]))
    skill = normalize_skill(cli_skill if cli_skill is not None else cfg.get("bot_skill", "mixed"))
    return bots, skill


def load_config(data_dir: Path) -> dict:
    cfg_path = data_dir / "launcher_config.json"
    if cfg_path.is_file():
        try:
            cfg = dict(DEFAULT_CONFIG)
            cfg.update(json.loads(cfg_path.read_text(encoding="utf-8")))
            cfg["bots"] = normalize_bots(cfg.get("bots"))
            cfg["bot_skill"] = normalize_skill(cfg.get("bot_skill"))
            return cfg
        except (OSError, json.JSONDecodeError, AttributeError, TypeError):
            pass
    return dict(DEFAULT_CONFIG)


def save_config(data_dir: Path, cfg: dict) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "launcher_config.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def find_wine_binary() -> str | None:
    """Locate bundled Wine inside netWAR.app or system Wine on macOS/Linux."""
    bundled_candidates = [
        RESOURCES_ROOT / "wine" / "Wine Devel.app" / "Contents" / "Resources" / "wine" / "bin" / "wine",
        RESOURCES_ROOT / "wine" / "Wine Staging.app" / "Contents" / "Resources" / "wine" / "bin" / "wine",
        RESOURCES_ROOT / "wine" / "Wine Stable.app" / "Contents" / "Resources" / "wine" / "bin" / "wine",
        RESOURCES_ROOT / "wine" / "bin" / "wine",
        RESOURCES_ROOT / "wine" / "Contents" / "Resources" / "wine" / "bin" / "wine",
        RESOURCES_ROOT / "wine" / "SharedSupport" / "wine" / "bin" / "wine",
        RESOURCES_ROOT / "wine" / "usr" / "bin" / "wine",
    ]
    for cand in bundled_candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)

    wine_root = RESOURCES_ROOT / "wine"
    if wine_root.is_dir():
        for p in wine_root.rglob("bin/wine"):
            if p.is_file() and os.access(p, os.X_OK):
                return str(p)

    for cmd in ("wine", "wine64"):
        found = shutil.which(cmd)
        if found:
            return found

    mac_wine_app = Path("/Applications/Wine Stable.app/Contents/Resources/wine/bin/wine")
    if mac_wine_app.is_file():
        return str(mac_wine_app)

    return None


def install_shims(game_dir: Path, server_ip: str) -> None:
    """Install wsock32.dll redirector, cnc-ddraw, and netwar_server.ini into game_dir."""
    if SHIM_DLL.is_file():
        shutil.copy2(SHIM_DLL, game_dir / "wsock32.dll")
    if DDRAW_DIR.is_dir():
        src_dll = DDRAW_DIR / "ddraw.dll"
        if src_dll.is_file():
            shutil.copy2(src_dll, game_dir / "ddraw.dll")
        src_ini = DDRAW_DIR / "ddraw.ini"
        if src_ini.is_file():
            dst_ini = game_dir / "ddraw.ini"
            # Upgrade older launcher defaults to movable windowed 640x480 config
            existing = dst_ini.read_text(encoding="utf-8", errors="ignore") if dst_ini.is_file() else ""
            if not existing or "width=960" in existing or "fullscreen=true" in existing:
                shutil.copy2(src_ini, dst_ini)
    (game_dir / "netwar_server.ini").write_text(server_ip.strip() + "\n", encoding="utf-8")


class EmbeddedServer:
    """Runs the 3 netWAR Revival Server services inside daemon threads."""

    def __init__(self, data_dir: Path, bots: int = 5, bot_skill: str = "mixed") -> None:
        self.data_dir = data_dir
        self.bots = normalize_bots(bots)
        self.bot_skill = normalize_skill(bot_skill)
        self.master = None
        self.chat = None
        self.arena = None

    def start(self) -> None:
        from arena_server import ArenaServer
        from chat_server import ChatServer
        from master_server import MasterServer
        from protocol import ARENA_TCP_PORT, ARENA_UDP_PORT, CHAT_PORT, MASTER_PORT
        from storage import UserStore

        log_path = self.data_dir / "server.log"
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
            handlers=[logging.FileHandler(log_path, encoding="utf-8")],
            force=True,
        )
        store = UserStore(str(self.data_dir / "users.json"), open_auth=True)
        self.master = MasterServer("127.0.0.1", MASTER_PORT, "127.0.0.1", ARENA_TCP_PORT, ARENA_UDP_PORT, store)
        self.chat = ChatServer("127.0.0.1", CHAT_PORT)
        trace_path = str(self.data_dir / "trace.jsonl") if os.environ.get("NETWAR_TRACE") else None
        self.arena = ArenaServer(
            "127.0.0.1", ARENA_TCP_PORT, ARENA_UDP_PORT, bot_count=self.bots,
            trace_path=trace_path, game_dir=str(self.data_dir / "game"),
            bot_skill=self.bot_skill,
        )
        try:
            self.master.start()
            self.chat.start()
            self.arena.start()
        except OSError as exc:
            self.stop()
            raise RuntimeError(
                f"Could not start local Revival Server on ports {MASTER_PORT}/{CHAT_PORT}/{ARENA_TCP_PORT}: {exc}\n\n"
                "Another server may already be running on this machine — stop it first or switch to 'Join Remote Server IP: 127.0.0.1'."
            ) from exc

    def stop(self) -> None:
        for svc in (self.arena, self.chat, self.master):
            if svc is not None:
                try:
                    svc.stop()
                except Exception:
                    pass


class GameSessionController:
    """Supervises one running netWAR process, capturing logs and supporting clean stop."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.wine_bin_dir: str | None = None
        self.wine_prefix: Path | None = None
        self.stop_requested = False

    def stop(self) -> None:
        self.stop_requested = True
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except OSError:
                pass
        if self.wine_bin_dir and self.wine_prefix:
            wineserver = Path(self.wine_bin_dir) / "wineserver"
            if wineserver.is_file():
                env = os.environ.copy()
                env["WINEPREFIX"] = str(self.wine_prefix)
                try:
                    subprocess.run([str(wineserver), "-k"], env=env, timeout=5, check=False)
                except Exception:
                    pass


def launch_game_process(
    data_dir: Path,
    server_ip: str,
    local_server: bool,
    bots: int,
    entry_exe: str = "NetWarApp.exe",
    bot_skill: str = "mixed",
    status_cb: Callable[[str], None] | None = None,
    controller: GameSessionController | None = None,
) -> int:
    game_dir = data_dir / "game"
    if not is_valid_game_dir(str(game_dir)):
        raise ExtractionError("Game files are not installed yet. Please select your CD/ISO first.")

    target_ip = "127.0.0.1" if local_server else (server_ip.strip() or "127.0.0.1")
    install_shims(game_dir, target_ip)

    exe_path = game_dir / entry_exe
    if not exe_path.is_file():
        exe_path = game_dir / "NetWarApp.exe"

    embedded = None
    if local_server:
        if status_cb:
            status_cb("Starting local Revival Server...")
        embedded = EmbeddedServer(data_dir, bots=bots, bot_skill=bot_skill)
        embedded.start()

    env = os.environ.copy()
    env["NETWAR_SERVER_IP"] = target_ip
    wine_log_path = data_dir / "wine.log"

    try:
        if platform.system() == "Windows":
            if status_cb:
                status_cb("netWAR is running...")
            with open(wine_log_path, "w", encoding="utf-8") as log_f:
                proc = subprocess.Popen(
                    [str(exe_path)],
                    cwd=str(game_dir),
                    env=env,
                    stdout=log_f,
                    stderr=subprocess.STDOUT,
                )
                if controller:
                    controller.proc = proc
                return proc.wait()

        wine_bin = find_wine_binary()
        if not wine_bin:
            raise RuntimeError(
                "Wine runtime not found. Bundle Wine into netWAR.app or install Wine on your system."
            )
        prefix = data_dir / "wineprefix"
        prefix.mkdir(parents=True, exist_ok=True)
        env["WINEPREFIX"] = str(prefix)
        env.setdefault("WINEDEBUG", "-all")
        wine_bin_dir = str(Path(wine_bin).parent)
        env["PATH"] = wine_bin_dir + os.pathsep + env.get("PATH", "")

        if controller:
            controller.wine_bin_dir = wine_bin_dir
            controller.wine_prefix = prefix

        if not (prefix / "drive_c" / "windows" / "syswow64" / "kernel32.dll").is_file():
            if status_cb:
                status_cb("Initializing Wine runtime (first launch only)...")
            init_env = env.copy()
            init_env["WINEDLLOVERRIDES"] = "mscoree,mshtml="
            wineboot_bin = Path(wine_bin_dir) / "wineboot"
            cmd = [str(wineboot_bin), "--init"] if wineboot_bin.is_file() else [wine_bin, "wineboot", "--init"]
            subprocess.run(cmd, env=init_env, check=False)
            wineserver_bin = Path(wine_bin_dir) / "wineserver"
            if wineserver_bin.is_file():
                subprocess.run([str(wineserver_bin), "-w"], env=init_env, check=False)

        env["WINEDLLOVERRIDES"] = (
            "wsock32=n,b;ddraw=n,b;msvcrtd=n,b;mfc42d=n,b;"
            "msvcirtd=n,b;mfcn42d=n,b;mfco42d=n,b"
        )

        if status_cb:
            status_cb("Launching netWAR...")

        launch_cmd = [wine_bin, str(exe_path)]

        with open(wine_log_path, "w", encoding="utf-8") as log_f:
            proc = subprocess.Popen(
                launch_cmd,
                cwd=str(game_dir),
                env=env,
                stdout=log_f,
                stderr=subprocess.STDOUT,
            )
            if controller:
                controller.proc = proc
            if status_cb:
                status_cb("netWAR is running (close the game window or click Stop Game to exit)")
            rc = proc.wait()
            return rc
    finally:
        if embedded is not None:
            embedded.stop()


def run_gui(data_dir: Path) -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext, ttk

    cfg = load_config(data_dir)
    game_dir = data_dir / "game"
    events: queue.Queue[tuple[str, object]] = queue.Queue()
    controller: GameSessionController | None = None
    running_flag = False

    root = tk.Tk()
    root.title("netWAR (1997) Revival")
    root.resizable(False, False)

    main = ttk.Frame(root, padding=16)
    main.grid(sticky="nsew")

    ttk.Label(main, text="netWAR (1997) Revival Launcher", font=("Helvetica", 15, "bold")).grid(
        row=0, column=0, columnspan=2, sticky="w", pady=(0, 6)
    )

    def show_controls_help() -> None:
        win = tk.Toplevel(root)
        win.title("netWAR Controls & Help")
        win.resizable(False, False)
        txt = scrolledtext.ScrolledText(win, width=74, height=24, font=("Courier", 11))
        txt.pack(padx=12, pady=12)
        txt.insert("1.0", HELP_TEXT)
        txt.config(state="disabled")
        ttk.Button(win, text="Close", command=win.destroy).pack(pady=(0, 10))

    ttk.Button(main, text="Controls & Help", command=show_controls_help).grid(
        row=0, column=2, sticky="e", pady=(0, 6)
    )

    status_var = tk.StringVar()
    mode_var = tk.StringVar(value=cfg.get("mode", "solo"))
    ip_var = tk.StringVar(value=cfg.get("remote_ip", "127.0.0.1"))
    bots_var = tk.StringVar(value=str(normalize_bots(cfg.get("bots"))))
    skill_var = tk.StringVar(value=normalize_skill(cfg.get("bot_skill")))
    skill_help_var = tk.StringVar(value=BOT_SKILL_HELP[skill_var.get()])

    def refresh_status() -> None:
        if is_valid_game_dir(str(game_dir)):
            status_var.set(f"Ready — Game installed at: {game_dir}")
        else:
            status_var.set("Game files not installed yet — choose your netWAR CD, ISO, or folder.")

    refresh_status()
    ttk.Label(main, textvariable=status_var, wraplength=480).grid(
        row=1, column=0, columnspan=3, sticky="w", pady=(0, 8)
    )

    def do_import(kind: str) -> None:
        if kind == "file":
            path = filedialog.askopenfilename(
                title="Select netWAR.iso or Wise Installer (.EXE)",
                filetypes=[("netWAR ISO / Installer", "*.iso *.ISO *.exe *.EXE"), ("All files", "*.*")],
            )
        else:
            path = filedialog.askdirectory(title="Select Mounted netWAR CD or Installed Folder")
        if not path:
            return
        status_var.set("Extracting game files...")
        progress.start(12)
        root.update_idletasks()
        try:
            summary = extract_game(path, str(game_dir))
            install_shims(game_dir, "127.0.0.1")
            refresh_status()
            messagebox.showinfo(
                "Extraction Complete",
                f"Imported {summary.edition} ({summary.files_extracted} files) from {summary.source_kind}.",
            )
        except Exception as exc:
            refresh_status()
            messagebox.showerror("Import Failed", str(exc))
        finally:
            progress.stop()

    src_frame = ttk.LabelFrame(main, text="1. Supply Your Copy of netWAR", padding=10)
    src_frame.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(0, 10))
    ttk.Button(src_frame, text="Select ISO / Installer EXE...", command=lambda: do_import("file")).grid(
        row=0, column=0, padx=(0, 8)
    )
    ttk.Button(src_frame, text="Select CD / Game Folder...", command=lambda: do_import("dir")).grid(
        row=0, column=1
    )

    net_frame = ttk.LabelFrame(main, text="2. Connection Mode", padding=10)
    net_frame.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(0, 10))

    ttk.Radiobutton(
        net_frame, text="Solo / Local Server (127.0.0.1)", variable=mode_var, value="solo"
    ).grid(row=0, column=0, sticky="w")
    ttk.Label(net_frame, text="AI Bots:").grid(row=0, column=1, padx=(12, 4), sticky="e")
    bots_spin = ttk.Spinbox(net_frame, from_=0, to=MAX_BOTS, width=4, textvariable=bots_var, wrap=False)
    bots_spin.grid(row=0, column=2, sticky="w")
    ttk.Label(net_frame, text="Bot skill:").grid(row=2, column=1, padx=(12, 4), pady=(6, 0), sticky="e")
    skill_box = ttk.Combobox(net_frame, textvariable=skill_var, values=BOT_SKILLS, width=9, state="readonly")
    skill_box.grid(row=2, column=2, pady=(6, 0), sticky="w")
    ttk.Label(net_frame, textvariable=skill_help_var, wraplength=440, foreground="#555555").grid(
        row=3, column=0, columnspan=4, sticky="w", pady=(4, 0)
    )

    def on_skill_change(*_args) -> None:
        skill_help_var.set(BOT_SKILL_HELP.get(skill_var.get(), ""))

    skill_var.trace_add("write", on_skill_change)

    def on_bots_focus_out(_event=None) -> None:
        bots_var.set(str(normalize_bots(bots_var.get())))

    bots_spin.bind("<FocusOut>", on_bots_focus_out)

    def refresh_bot_controls(*_args) -> None:
        state = "normal" if mode_var.get() == "solo" else "disabled"
        bots_spin.config(state=state)
        skill_box.config(state="readonly" if state == "normal" else "disabled")

    mode_var.trace_add("write", refresh_bot_controls)
    refresh_bot_controls()

    ttk.Radiobutton(
        net_frame, text="Join Remote Server IP:", variable=mode_var, value="remote"
    ).grid(row=1, column=0, sticky="w", pady=(6, 0))
    ttk.Entry(net_frame, textvariable=ip_var, width=22).grid(
        row=1, column=1, columnspan=2, sticky="ew", pady=(6, 0)
    )

    progress = ttk.Progressbar(main, mode="indeterminate", length=480)
    progress.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(0, 8))

    btn_frame = ttk.Frame(main)
    btn_frame.grid(row=5, column=0, columnspan=3, sticky="ew")
    btn_frame.columnconfigure(0, weight=3)
    btn_frame.columnconfigure(1, weight=1)

    launch_btn = ttk.Button(btn_frame, text="Launch netWAR")
    launch_btn.grid(row=0, column=0, sticky="ew", ipady=6, padx=(0, 8))

    stop_btn = ttk.Button(btn_frame, text="Stop Game", state="disabled")
    stop_btn.grid(row=0, column=1, sticky="ew", ipady=6)

    def on_stop() -> None:
        if controller is not None:
            status_var.set("Stopping netWAR...")
            controller.stop()

    stop_btn.config(command=on_stop)

    def on_launch() -> None:
        nonlocal controller, running_flag
        if running_flag:
            return
        if not is_valid_game_dir(str(game_dir)):
            messagebox.showwarning("Game Not Installed", "Please select your netWAR ISO, CD, or folder first.")
            return
        new_cfg = {
            "mode": mode_var.get(),
            "remote_ip": ip_var.get().strip() or "127.0.0.1",
            "bots": normalize_bots(bots_var.get()),
            "bot_skill": normalize_skill(skill_var.get()),
            "entry_exe": "NetWarApp.exe",
        }
        save_config(data_dir, new_cfg)
        running_flag = True
        controller = GameSessionController()
        launch_btn.config(state="disabled")
        stop_btn.config(state="normal")
        progress.start(12)
        status_var.set("Preparing launch...")

        def worker(sess_ctrl: GameSessionController) -> None:
            try:
                rc = launch_game_process(
                    data_dir=data_dir,
                    server_ip=new_cfg["remote_ip"],
                    local_server=(new_cfg["mode"] == "solo"),
                    bots=new_cfg["bots"],
                    bot_skill=new_cfg["bot_skill"],
                    entry_exe="NetWarApp.exe",
                    status_cb=lambda msg: events.put(("status", msg)),
                    controller=sess_ctrl,
                )
                events.put(("done", (rc, None, sess_ctrl.stop_requested)))
            except Exception as exc:
                events.put(("done", (-1, str(exc), sess_ctrl.stop_requested)))

        threading.Thread(target=worker, args=(controller,), daemon=True).start()

    def poll_events() -> None:
        nonlocal running_flag, controller
        try:
            while True:
                kind, payload = events.get_nowait()
                if kind == "status":
                    status_var.set(str(payload))
                elif kind == "done":
                    rc, err, user_stopped = payload  # type: ignore[misc]
                    running_flag = False
                    controller = None
                    progress.stop()
                    launch_btn.config(state="normal")
                    stop_btn.config(state="disabled")
                    refresh_status()
                    if err:
                        messagebox.showerror("Launch Failed", str(err))
                    elif rc not in (0, None) and not user_stopped:
                        wine_log = data_dir / "wine.log"
                        messagebox.showwarning(
                            "netWAR Exited Unexpectedly",
                            f"netWAR exited with code {rc}.\n\n"
                            "Note: Clicking the unfinished 1997 Find or Options buttons in the lobby "
                            "can cause NetWarApp.exe to crash.\n\n"
                            f"Log saved to:\n{wine_log}",
                        )
        except queue.Empty:
            pass
        root.after(150, poll_events)

    launch_btn.config(command=on_launch)
    root.after(150, poll_events)

    def on_close() -> None:
        if controller is not None:
            controller.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()
    return 0


def _osascript(script: str) -> str:
    res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "Cancelled")
    return res.stdout.strip()


def run_macos_osascript_ui(data_dir: Path) -> int:
    """Native macOS dialog fallback when Python Tkinter is unavailable."""
    cfg = load_config(data_dir)
    game_dir = data_dir / "game"

    while True:
        installed = is_valid_game_dir(str(game_dir))
        mode = cfg.get("mode", "solo")
        target = "Local Solo Server (127.0.0.1)" if mode == "solo" else f"Remote ({cfg.get('remote_ip', '127.0.0.1')})"
        status = f"Installed: {game_dir}" if installed else "Not installed yet (select your ISO/CD/EXE/folder)."
        msg = f"netWAR (1997) Revival\\n\\n{status}\\nServer: {target} | Bots: {cfg.get('bots')} ({cfg.get('bot_skill')})"

        if installed:
            script = (
                f'button returned of (display dialog "{msg}" '
                'buttons {"Select CD/ISO...", "Settings...", "Launch netWAR"} '
                'default button "Launch netWAR" with title "netWAR Revival")'
            )
        else:
            script = (
                f'button returned of (display dialog "{msg}" '
                'buttons {"Cancel", "Select Folder...", "Select ISO/EXE..."} '
                'default button "Select ISO/EXE..." with title "netWAR Revival")'
            )
        try:
            choice = _osascript(script)
        except RuntimeError:
            return 0

        if choice in ("Select CD/ISO...", "Select ISO/EXE...", "Select Folder..."):
            try:
                if choice == "Select Folder...":
                    src = _osascript('POSIX path of (choose folder with prompt "Select Mounted netWAR CD or Installed Folder")')
                else:
                    pick = _osascript(
                        'button returned of (display dialog "Choose source type:" '
                        'buttons {"CD / Game Folder", "ISO / Installer EXE"} default button "ISO / Installer EXE")'
                    )
                    if pick == "CD / Game Folder":
                        src = _osascript('POSIX path of (choose folder with prompt "Select Mounted netWAR CD or Installed Folder")')
                    else:
                        src = _osascript('POSIX path of (choose file with prompt "Select netWAR.iso or Wise Installer (.EXE)")')
                summary = extract_game(src.rstrip("/"), str(game_dir))
                install_shims(game_dir, cfg.get("remote_ip", "127.0.0.1"))
                _osascript(
                    f'display alert "Extraction Complete" message "Imported {summary.edition} ({summary.files_extracted} files)."'
                )
            except Exception as exc:
                if "Cancelled" not in str(exc) and "-128" not in str(exc):
                    subprocess.run(["osascript", "-e", f'display alert "Import Failed" message "{str(exc)}"'], check=False)
            continue

        if choice == "Settings...":
            try:
                mode_pick = _osascript(
                    'button returned of (display dialog "Choose connection mode:" '
                    'buttons {"Remote Server IP", "Solo / Local Server"} default button "Solo / Local Server")'
                )
                if mode_pick == "Solo / Local Server":
                    cfg["mode"] = "solo"
                    bots_str = _osascript(
                        f'text returned of (display dialog "AI Bots (0-8):" default answer "{cfg.get("bots")}")'
                    )
                    cfg["bots"] = normalize_bots(bots_str, cfg.get("bots", DEFAULT_CONFIG["bots"]))
                    skill_pick = _osascript(
                        'choose from list {"mixed", "rookie", "regular", "veteran"} '
                        f'with prompt "Bot skill (mixed is recommended):" default items {{"{cfg.get("bot_skill", "mixed")}"}}'
                    )
                    cfg["bot_skill"] = normalize_skill(skill_pick, cfg.get("bot_skill", "mixed"))
                else:
                    cfg["mode"] = "remote"
                    ip_str = _osascript(
                        f'text returned of (display dialog "Enter Revival Server IP:" default answer "{cfg.get("remote_ip", "127.0.0.1")}")'
                    )
                    cfg["remote_ip"] = ip_str.strip() or "127.0.0.1"
                save_config(data_dir, cfg)
            except Exception:
                pass
            continue

        if choice == "Launch netWAR":
            try:
                rc = launch_game_process(
                    data_dir=data_dir,
                    server_ip=cfg.get("remote_ip", "127.0.0.1"),
                    local_server=(cfg.get("mode", "solo") == "solo"),
                    bots=normalize_bots(cfg.get("bots")),
                    bot_skill=normalize_skill(cfg.get("bot_skill")),
                    entry_exe="NetWarApp.exe",
                )
                if rc not in (0, None):
                    subprocess.run(
                        [
                            "osascript",
                            "-e",
                            f'display alert "netWAR Exited Unexpectedly" message "Exit code {rc}. See {data_dir / "wine.log"}"',
                        ],
                        check=False,
                    )
            except Exception as exc:
                subprocess.run(["osascript", "-e", f'display alert "Launch Failed" message "{str(exc)}"'], check=False)
            return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="netWAR (1997) Revival Launcher")
    parser.add_argument("--data-dir", default=str(get_app_data_dir()), help="App data directory")
    parser.add_argument("--extract", metavar="PATH", help="Extract ISO, CD folder, EXE, or game folder")
    parser.add_argument("--launch", action="store_true", help="Launch immediately without GUI")
    parser.add_argument("--server", default=None, help="Remote server IP (omit for local solo server)")
    parser.add_argument("--bots", type=int, default=None, help="Local server AI bots (0-8); default: saved setting")
    parser.add_argument("--bot-skill", default=None, choices=list(BOT_SKILLS),
                        help="AI bot skill tier (local server); default: saved setting")
    parser.add_argument("--trace", action="store_true", help="Record all arena packets to <data-dir>/trace.jsonl (protocol capture)")
    parser.add_argument("--exe", default="NetWarApp.exe", choices=["NetWarApp.exe", "netwar.exe"])
    parser.add_argument("--no-tk", action="store_true", help="Use native macOS dialogs instead of Tkinter")
    args = parser.parse_args()
    if args.trace:
        os.environ["NETWAR_TRACE"] = "1"

    data_dir = Path(args.data_dir)
    bots, bot_skill = resolve_bot_settings(args.bots, args.bot_skill, load_config(data_dir))
    game_dir = data_dir / "game"

    if args.extract:
        summary = extract_game(args.extract, str(game_dir))
        install_shims(game_dir, args.server or "127.0.0.1")
        print(
            f"Extracted {summary.edition} ({summary.files_extracted} files, "
            f"{summary.total_bytes} bytes) into {game_dir}"
        )
        if not args.launch:
            return 0

    if args.launch:
        local = args.server is None
        return launch_game_process(
            data_dir=data_dir,
            server_ip=args.server or "127.0.0.1",
            local_server=local,
            bots=bots,
            bot_skill=bot_skill,
            entry_exe=args.exe,
        )

    if args.no_tk and platform.system() == "Darwin":
        return run_macos_osascript_ui(data_dir)

    try:
        return run_gui(data_dir)
    except Exception:
        if platform.system() == "Darwin":
            return run_macos_osascript_ui(data_dir)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
