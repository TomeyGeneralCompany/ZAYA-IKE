#!/usr/bin/env python3
"""Cross-platform self-contained El Grande runtime for Windows, macOS, and ChromeOS.

Runs all local El Grande services in one managed application with zero GitHub
or systemd dependency:
  - Stage-Gated Local Qwen Controller (127.0.0.1:8766)
  - El Grande Job Desk & Operations (127.0.0.1:8765)
  - Prospects, Outreach & Power Dialer (127.0.0.1:5050)
  - Built-in 15-minute Autopilot scheduler thread
"""

from __future__ import annotations

import argparse
from http.server import ThreadingHTTPServer
import logging
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import webbrowser

APP_VERSION = "0.30.1"
DESK_URL = "http://127.0.0.1:8765"


class _ReuseThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _bundle_root() -> Path:
    if getattr(sys, "frozen", False):
        # PyInstaller --onedir places data under _MEIPASS (PyInstaller 6: _internal/)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            cand = Path(meipass)
            if (cand / "integrations" / "all_by_devoll" / "desk.py").is_file():
                return cand
        exe_dir = Path(sys.executable).resolve().parent
        for cand in (exe_dir, exe_dir / "_internal", exe_dir.parent / "Resources"):
            if (cand / "integrations" / "all_by_devoll" / "desk.py").is_file():
                return cand
        return exe_dir
    return Path(__file__).resolve().parent.parent


def _port_open(port: int, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _ensure_home_dirs() -> tuple[Path, Path, Path]:
    home = Path.home()
    cfg_dir = home / ".config" / "el-grande"
    data_dir = home / ".local" / "share" / "el-grande"
    outreach_dir = data_dir / "outreach"
    for d in (cfg_dir, data_dir, data_dir / "data", outreach_dir):
        d.mkdir(parents=True, exist_ok=True)
        try:
            d.chmod(0o700)
        except OSError:
            pass
    return cfg_dir, data_dir, outreach_dir


def _setup_logging(data_dir: Path) -> logging.Logger:
    log_path = data_dir / "desktop.log"
    handlers: list[logging.Handler] = [logging.FileHandler(log_path, encoding="utf-8")]
    if sys.stderr is not None and not getattr(sys, "frozen", False):
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
        handlers=handlers,
        force=True,
    )
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    return logging.getLogger("el-grande.desktop")


def _configure_environment(root: Path, cfg_dir: Path, data_dir: Path, outreach_dir: Path) -> None:
    token_file = cfg_dir / "qwen-controller.token"
    if token_file.is_file() and len(token_file.read_text(encoding="utf-8").strip()) >= 32:
        token = token_file.read_text(encoding="utf-8").strip()
    else:
        token = secrets.token_hex(32)
        token_file.write_text(token + "\n", encoding="utf-8")
        try:
            token_file.chmod(0o600)
        except OSError:
            pass

    desk_dir = root / "integrations" / "all_by_devoll"
    outreach_pkg = root / "outreach"
    for p in (str(outreach_pkg), str(desk_dir), str(root)):
        if p not in sys.path:
            sys.path.insert(0, p)

    env_path = cfg_dir / "desk.env"
    os.environ["EL_GRANDE_EMBEDDED"] = "1"
    os.environ["EL_GRANDE_BUNDLE_ROOT"] = str(root)
    os.environ["ABD_DB"] = str(data_dir / "data" / "tickets.sqlite3")
    os.environ["OUTLEAD_HOME"] = str(outreach_dir)
    os.environ["OUTLEAD_ENV_FILE"] = str(env_path)
    seed_csv = outreach_pkg / "data" / "manistee-county-prospects.csv"
    if seed_csv.is_file():
        os.environ["OUTLEAD_SEED_CSV"] = str(seed_csv)
    os.environ["EL_GRANDE_CONTROLLER_DB"] = str(data_dir / "data" / "qwen-controller.sqlite3")
    os.environ["EL_GRANDE_CONTROLLER_BIND"] = "127.0.0.1"
    os.environ["EL_GRANDE_CONTROLLER_PORT"] = "8766"
    os.environ["EL_GRANDE_CONTROLLER_URL"] = "http://127.0.0.1:8766"
    os.environ["EL_GRANDE_CONTROLLER_TOKEN"] = token
    os.environ.setdefault("EL_GRANDE_OLLAMA_URL", "http://127.0.0.1:11434/api/chat")
    os.environ.setdefault("EL_GRANDE_QWEN_MODEL", "qwen3:4b")

    if env_path.is_file():
        try:
            from dotenv import load_dotenv
            load_dotenv(env_path, override=False)
        except Exception:
            for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())


def _maybe_start_ollama(log: logging.Logger) -> None:
    if _port_open(11434):
        return
    ollama_bin = shutil.which("ollama")
    if not ollama_bin:
        for cand in (
            "/usr/local/bin/ollama",
            "/opt/homebrew/bin/ollama",
            str(Path.home() / "AppData" / "Local" / "Programs" / "Ollama" / "ollama.exe"),
        ):
            if Path(cand).is_file():
                ollama_bin = cand
                break
    if not ollama_bin:
        return
    try:
        kwargs: dict = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "stdin": subprocess.DEVNULL,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen([ollama_bin, "serve"], **kwargs)
        log.info("Started local Ollama service (%s).", ollama_bin)
    except Exception as exc:
        log.warning("Could not auto-start Ollama: %s", exc)


def _install_macos_launch_agent(log: logging.Logger) -> None:
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return
    exe = Path(sys.executable).resolve()
    if "/Applications/" not in str(exe):
        return
    plist_dir = Path.home() / "Library" / "LaunchAgents"
    plist_path = plist_dir / "com.tomeygeneral.elgrande.plist"
    if plist_path.exists():
        return
    try:
        plist_dir.mkdir(parents=True, exist_ok=True)
        plist_path.write_text(
            f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>com.tomeygeneral.elgrande</string>
    <key>ProgramArguments</key>
    <array>
        <string>{exe}</string>
        <string>--background</string>
    </array>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><true/>
</dict>
</plist>
""",
            encoding="utf-8",
        )
        log.info("Installed macOS LaunchAgent at %s", plist_path)
    except OSError as exc:
        log.warning("Could not write macOS LaunchAgent: %s", exc)


def _supervise(name: str, fn, stop_event: threading.Event, log: logging.Logger) -> None:
    while not stop_event.is_set():
        try:
            log.info("Starting %s...", name)
            fn()
        except Exception:
            log.exception("Service %s exited unexpectedly; restarting in 3s", name)
            stop_event.wait(3.0)


def _serve_qwen_controller() -> None:
    import qwen_controller_server as qcs
    server = _ReuseThreadingHTTPServer(("127.0.0.1", qcs.PORT), qcs.Handler)
    server.serve_forever()


def _serve_desk() -> None:
    import desk
    desk.init()
    server = _ReuseThreadingHTTPServer(("127.0.0.1", 8765), desk.Handler)
    server.serve_forever()


def _serve_outreach(log: logging.Logger) -> None:
    try:
        import seed_initial_contacts
        seed_initial_contacts.main()
    except Exception:
        log.exception("Initial prospect seeding skipped")
    from webui import app as outreach_app
    try:
        from trading import engine as _trading_engine
        _trading_engine.start_fast_trader_thread()
    except Exception:
        log.exception("Fast trading loop startup skipped")
    try:
        from auctions import scanner as _auction_scanner
        _auction_scanner.start_auction_autopilot_thread()
    except Exception:
        log.exception("Property auctions autopilot startup skipped")
    try:
        from studio import books as _book_engine
        _book_engine.start_book_autopilot_thread()
    except Exception:
        log.exception("Book writer autopilot startup skipped")
    try:
        from studio import coder as _coder_engine
        _coder_engine.start_coder_autopilot_thread()
    except Exception:
        log.exception("Integrated coder autopilot startup skipped")
    outreach_app.app.run(host="127.0.0.1", port=5050, debug=False, use_reloader=False, threaded=True)


def _autopilot_loop(stop_event: threading.Event, log: logging.Logger) -> None:
    # First check 60s after boot, then every 15 minutes
    if stop_event.wait(60.0):
        return
    while not stop_event.is_set():
        try:
            import automatic_sender
            automatic_sender.main()
        except Exception:
            log.exception("Autopilot tick failed")
        if stop_event.wait(900.0):
            return


def _run_control_window(stop_event: threading.Event, log: logging.Logger) -> bool:
    """Show a clean pure-black + teal control window so users can reopen or quit El Grande."""
    try:
        import tkinter as tk
    except Exception:
        return False
    try:
        win = tk.Tk()
    except Exception:
        return False
    win.title(f"El Grande v{APP_VERSION} — Tomey General Company")
    win.geometry("420x590")
    win.configure(bg="#000000")
    win.resizable(False, False)

    tk.Label(
        win, text="EL GRANDE", fg="#ffffff", bg="#000000", font=("Segoe UI", 22, "bold")
    ).pack(pady=(20, 4))
    tk.Label(
        win,
        text="Desk (:8765), Prospects (:5050) & Autopilot are running locally.",
        fg="#00c4bf",
        bg="#000000",
        font=("Segoe UI", 10),
    ).pack(pady=(0, 18))

    btn_style = {
        "fg": "#ffffff",
        "bg": "#00beb6",
        "activebackground": "#009f99",
        "activeforeground": "#ffffff",
        "relief": "flat",
        "font": ("Segoe UI", 11, "bold"),
        "width": 26,
        "pady": 8,
        "cursor": "hand2",
    }
    tk.Button(win, text="Open El Grande Desk", command=lambda: webbrowser.open(DESK_URL), **btn_style).pack(pady=5)
    tk.Button(
        win,
        text="Open Prospects & Outreach",
        command=lambda: webbrowser.open("http://127.0.0.1:5050/prospects"),
        **btn_style,
    ).pack(pady=5)
    tk.Button(
        win,
        text="Open 24/7 Acquisitions",
        command=lambda: webbrowser.open("http://127.0.0.1:5050/acquisitions"),
        **btn_style,
    ).pack(pady=5)
    tk.Button(
        win,
        text="Open Stock Trader",
        command=lambda: webbrowser.open("http://127.0.0.1:5050/trading"),
        **btn_style,
    ).pack(pady=5)
    tk.Button(
        win,
        text="Open Command Center",
        command=lambda: webbrowser.open("http://127.0.0.1:5050/command"),
        **btn_style,
    ).pack(pady=4)
    tk.Button(
        win,
        text="Open Property Auctions",
        command=lambda: webbrowser.open("http://127.0.0.1:5050/auctions"),
        **btn_style,
    ).pack(pady=4)
    tk.Button(
        win,
        text="Open AFK Book Writer",
        command=lambda: webbrowser.open("http://127.0.0.1:5050/books"),
        **btn_style,
    ).pack(pady=4)
    tk.Button(
        win,
        text="Open AFK Integrated Coder",
        command=lambda: webbrowser.open("http://127.0.0.1:5050/coder"),
        **btn_style,
    ).pack(pady=4)
    tk.Button(
        win,
        text="Open Meditation (Chill Teal)",
        command=lambda: webbrowser.open("http://127.0.0.1:5050/meditation"),
        **btn_style,
    ).pack(pady=4)

    def _quit():
        stop_event.set()
        try:
            win.destroy()
        except Exception:
            pass
        os._exit(0)

    tk.Button(
        win,
        text="Quit El Grande",
        command=_quit,
        fg="#ffffff",
        bg="#c9031e",
        activebackground="#a10218",
        activeforeground="#ffffff",
        relief="flat",
        font=("Segoe UI", 10, "bold"),
        width=26,
        pady=6,
        cursor="hand2",
    ).pack(pady=(10, 12))

    win.protocol("WM_DELETE_WINDOW", _quit)
    try:
        win.mainloop()
    except KeyboardInterrupt:
        _quit()
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="El Grande cross-platform desktop runtime")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    parser.add_argument("--background", action="store_true", help="Run headless without control window")
    parser.add_argument("--version", action="store_true", help="Print version and exit")
    args = parser.parse_args(argv)

    if args.version:
        print(f"El Grande {APP_VERSION}")
        return 0

    # Single-instance fast path: if already running, just open the Desk tab
    if _port_open(8765) and _port_open(5050):
        if not args.no_browser and not args.background:
            webbrowser.open(DESK_URL)
        return 0

    root = _bundle_root()
    cfg_dir, data_dir, outreach_dir = _ensure_home_dirs()
    log = _setup_logging(data_dir)
    _configure_environment(root, cfg_dir, data_dir, outreach_dir)
    _maybe_start_ollama(log)
    if not args.background:
        _install_macos_launch_agent(log)

    stop_event = threading.Event()
    for name, target in (
        ("qwen-controller", _serve_qwen_controller),
        ("desk", _serve_desk),
        ("outreach", lambda: _serve_outreach(log)),
    ):
        threading.Thread(
            target=_supervise, args=(name, target, stop_event, log), name=f"eg-{name}", daemon=True
        ).start()

    threading.Thread(
        target=_autopilot_loop, args=(stop_event, log), name="eg-autopilot", daemon=True
    ).start()

    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        if _port_open(8765) and _port_open(5050):
            break
        time.sleep(0.2)

    log.info(
        "El Grande desktop ready (desk=%s outreach=%s controller=%s)",
        _port_open(8765),
        _port_open(5050),
        _port_open(8766),
    )

    if not args.no_browser and not args.background:
        webbrowser.open(DESK_URL)

    def _handle_sig(_signum, _frame):
        stop_event.set()
        os._exit(0)

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_sig)
            except Exception:
                pass

    if not args.background and not args.no_browser:
        if _run_control_window(stop_event, log):
            return 0

    try:
        while not stop_event.is_set():
            time.sleep(1.0)
    except KeyboardInterrupt:
        stop_event.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
