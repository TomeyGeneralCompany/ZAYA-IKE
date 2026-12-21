#!/usr/bin/env python3
"""Graphical first-run configuration and launcher. No terminal required."""
import os
import base64
from pathlib import Path
import subprocess
import sqlite3
import sys
import time
import secrets
from tkinter import messagebox
import urllib.request
import webbrowser

ENV=Path.home()/".config"/"el-grande"/"desk.env"
DATA=Path.home()/".local"/"share"/"el-grande"
URL="http://127.0.0.1:8765"

def read_env():
    vals={}
    if ENV.exists():
        for line in ENV.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k,v=line.split("=",1);vals[k]=v
    return vals

def write_env(values):
    ENV.parent.mkdir(parents=True,exist_ok=True)
    ENV.parent.chmod(0o700)
    keep=read_env()
    keep.update(values)
    # systemd environment file: do not allow newlines/quotes/control characters.
    for k,v in keep.items():
        if not k.replace("_","").isalnum() or any(c in v for c in ("\n","\r","\"","'","\\","%")):
            raise ValueError("Invalid configuration characters")
    ENV.write_text("".join(f"{k}={v}\n" for k,v in sorted(keep.items())))
    ENV.chmod(0o600)

def service(*args):
    return subprocess.run(["systemctl","--user",*args],capture_output=True,text=True,timeout=20)

def prepare_local_data():
    DATA.mkdir(parents=True,exist_ok=True)
    DATA.chmod(0o700)
    (DATA / "data").mkdir(exist_ok=True)
    (DATA / "data").chmod(0o700)
    (DATA / "outreach").mkdir(exist_ok=True)
    (DATA / "outreach").chmod(0o700)
    local_db=DATA / "data" / "tickets.sqlite3"
    if not local_db.exists():
        # Migrate any tickets from the earlier developer checkout.
        old=Path.home() / "Applications" / "el-grande" / "integrations" / "all_by_devoll" / "data" / "tickets.sqlite3"
        if old.exists():
            with sqlite3.connect(old) as source, sqlite3.connect(local_db) as dest:
                source.backup(dest)


def read_optional_defaults():
    """Optional site defaults shipped beside the launcher for custom builds."""
    defaults_path = Path(__file__).resolve().parent / "defaults.env"
    vals = {}
    if defaults_path.exists():
        for line in defaults_path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
    return vals


def ensure_first_run_defaults():
    # Prepare local config with safe defaults and mark fresh installs for the
    # guided first-run onboarding wizard (email, business identity, and model
    # template). Existing configured installations skip straight to the desk.
    prepare_local_data()
    existing = read_env()
    shipped = read_optional_defaults()

    def default_for(key, fallback="", alias=""):
        if key in shipped:
            return shipped[key]
        val = os.getenv("EL_GRANDE_DEFAULT_" + key)
        if val is not None:
            return val
        if alias:
            alias_val = os.getenv("EL_GRANDE_DEFAULT_" + alias)
            if alias_val is not None:
                return alias_val
        return fallback

    already_configured = bool(
        existing.get("OUTREACH_BUSINESS_NAME")
        or existing.get("SMTP_EMAIL")
        or existing.get("ABD_IMAP_USER")
    )
    values = {
        "ABD_OWNER_REPORT_TO": default_for("ABD_OWNER_REPORT_TO", "", "OWNER_REPORT_TO"),
        "ABD_IMAP_USER": default_for("ABD_IMAP_USER", "", "IMAP_USER"),
        "ABD_IMAP_APP_PASSWORD": "",
        "ABD_DB": str(DATA / "data" / "tickets.sqlite3"),
        "ABD_BIND": "127.0.0.1",
        "ABD_DASHBOARD_PASSWORD": "",
        "EL_GRANDE_CONTROLLER_BIND": default_for("EL_GRANDE_CONTROLLER_BIND", "127.0.0.1"),
        "EL_GRANDE_CONTROLLER_TOKEN": secrets.token_urlsafe(48),
        "EL_GRANDE_CONTROLLER_URL": "http://127.0.0.1:8766",
        "EL_GRANDE_QWEN_MODEL": "ike-sovereign:latest",
        "EL_GRANDE_QWEN_NUM_CTX": "4096",
        "EL_GRANDE_READ_CHUNK_BYTES": "2400",
        "IKE_URL": "http://127.0.0.1:11435",
        "EL_GRANDE_QWEN_NUM_THREADS": "4",
        "EL_GRANDE_OLLAMA_QUEUE_TIMEOUT_SECONDS": "3600",
        "EL_GRANDE_OLLAMA_INFERENCE_TIMEOUT_SECONDS": "600",
        "EL_GRANDE_OLLAMA_URL": "http://127.0.0.1:11435/api/chat",
        "EL_GRANDE_SETUP_COMPLETE": "1" if already_configured else "0",
        "SMTP_HOST": default_for("SMTP_HOST", "smtp.gmail.com"),
        "SMTP_PORT": default_for("SMTP_PORT", "587"),
        "IMAP_HOST": default_for("IMAP_HOST", "imap.gmail.com"),
        "IMAP_PORT": default_for("IMAP_PORT", "993"),
        "OUTREACH_FROM_NAME": default_for("OUTREACH_FROM_NAME", "", "FROM_NAME"),
        "OUTREACH_TITLE": default_for("OUTREACH_TITLE", "", "TITLE"),
        "OUTREACH_BUSINESS_NAME": default_for("OUTREACH_BUSINESS_NAME", "", "BUSINESS_NAME"),
        "OUTREACH_CONTACT_EMAIL": default_for("OUTREACH_CONTACT_EMAIL", "", "CONTACT_EMAIL"),
        "OUTREACH_WEBSITE": default_for("OUTREACH_WEBSITE", "", "WEBSITE"),
        "OUTREACH_AUTOSEND_ENABLED": "0",
    }
    write_env({key: value for key, value in values.items() if key not in existing})

def try_dashboard(settings):
    request = urllib.request.Request(URL + "/ready")
    password = settings.get("ABD_DASHBOARD_PASSWORD")
    if password:
        token = base64.b64encode(("operator:" + password).encode("utf-8")).decode("ascii")
        request.add_header("Authorization", "Basic " + token)
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status == 200 and response.read(16) == b"ready-local"
    except (OSError, ValueError):
        return False


def open_dashboard():
    try:
        prepare_local_data()
    except OSError as err:
        messagebox.showerror("El Grande storage", str(err))
        return
    settings = read_env()
    service("daemon-reload")
    service("enable", "--now", "el-grande-ike-bridge.service")
    controller = service("enable", "el-grande-qwen-controller.service")
    if not controller.returncode:
        controller = service("restart", "el-grande-qwen-controller.service")
    if controller.returncode:
        messagebox.showerror("El Grande startup", controller.stderr.strip() or "Could not start the Qwen controller.")
        return
    if not try_dashboard(settings):
        desk = service("enable", "el-grande-desk.service")
        if not desk.returncode:
            # Also replaces any still-running pre-upgrade desk with no readiness route.
            desk = service("restart", "el-grande-desk.service")
        if desk.returncode:
            messagebox.showerror("El Grande startup", desk.stderr.strip() or "Could not start the service.")
            return
    outreach = service("enable", "el-grande-outreach.service")
    if not outreach.returncode:
        outreach = service("restart", "el-grande-outreach.service")
    if outreach.returncode:
        messagebox.showerror(
            "El Grande outreach startup",
            outreach.stderr.strip() or "The local prospecting and email service could not start.")
    timer = service("enable", "--now", "el-grande-outreach-send.timer")
    if timer.returncode:
        messagebox.showerror(
            "El Grande email scheduler",
            timer.stderr.strip() or "The email scheduler could not start.")
    for _ in range(40):
        if try_dashboard(settings):
            webbrowser.open(URL + ("/settings" if "--setup" in sys.argv else ""))
            return
        time.sleep(0.25)
    messagebox.showerror("El Grande startup", "The shop is not ready. See the El Grande desk service log for startup details.")


def main():
    try:
        ensure_first_run_defaults()
        open_dashboard()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        messagebox.showerror("El Grande startup", str(exc))


if __name__ == "__main__":
    main()
