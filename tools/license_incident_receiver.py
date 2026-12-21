#!/usr/bin/env python3
"""Standalone Vendor Receiver for El Grande Lockout Incidents & Case Appeals.

Run this on your own server behind HTTPS (Caddy/Nginx) and set
`EL_GRANDE_INCIDENT_WEBHOOK_URL=https://license.tomeygeneral.com/v1/license-incident`
(or update `DEFAULT_INCIDENT_WEBHOOK_URL` in `license_guard.py`) before building
commercial `.deb` releases.

This file lives in `tools/` and is NOT packaged into customer `.deb` releases.

Optional environment variables:
  VENDOR_INCIDENT_BIND      Default: 127.0.0.1 (put behind TLS reverse proxy)
  VENDOR_INCIDENT_PORT      Default: 8899
  VENDOR_INCIDENT_DB        Default: ~/.el-grande-vendor/vendor_incidents.db
  VENDOR_ALERT_TO           Email address to notify on lockouts/appeals
  VENDOR_SMTP_USER          Gmail address used to send vendor alerts
  VENDOR_SMTP_PASSWORD      Gmail app password used to send vendor alerts
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import smtplib
import sqlite3
import ssl

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("el-grande-vendor-receiver")

DEFAULT_DB = Path.home() / ".el-grande-vendor" / "vendor_incidents.db"
MAX_BODY_BYTES = 16384

DDL = """
CREATE TABLE IF NOT EXISTS received_incidents(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at TEXT NOT NULL,
    remote_ip TEXT NOT NULL,
    event TEXT NOT NULL,
    incident_id TEXT NOT NULL,
    lockout_code TEXT NOT NULL,
    machine_id TEXT NOT NULL,
    copied_machine_id TEXT NOT NULL DEFAULT '',
    copied_licensee TEXT NOT NULL DEFAULT '',
    copied_order_id TEXT NOT NULL DEFAULT '',
    appeal_contact_name TEXT NOT NULL DEFAULT '',
    appeal_contact_info TEXT NOT NULL DEFAULT '',
    appeal_order_number TEXT NOT NULL DEFAULT '',
    appeal_explanation TEXT NOT NULL DEFAULT '',
    raw_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_received_incidents_id ON received_incidents(incident_id);
CREATE INDEX IF NOT EXISTS idx_received_incidents_order ON received_incidents(copied_order_id);
"""


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with sqlite3.connect(str(db_path), timeout=10) as con:
        con.executescript(DDL)


def send_vendor_alert_email(record: dict, *, send_fn=None) -> bool:
    to_addr = os.getenv("VENDOR_ALERT_TO", "").strip()
    user = os.getenv("VENDOR_SMTP_USER", "").strip()
    pw = os.getenv("VENDOR_SMTP_PASSWORD", "").strip()
    if not (to_addr and user and pw) and send_fn is None:
        return False

    ev = record["event"]
    subject = (
        f"[El Grande {ev.upper()}] {record['incident_id']} — "
        f"{record['lockout_code']} ({record['machine_id']})"
    )
    lines = [
        f"Event: {ev}",
        f"Incident ID: {record['incident_id']}",
        f"Lockout Code: {record['lockout_code']}",
        f"Machine ID: {record['machine_id']}",
        f"Caller Public IP: {record['remote_ip']}",
        f"Received At (UTC): {record['received_at']}",
        "",
        "Copied / Present License Details (if any):",
        f"  Original Licensed Machine ID: {record['copied_machine_id'] or '(none)'}",
        f"  Original Licensee: {record['copied_licensee'] or '(none)'}",
        f"  Original Order ID: {record['copied_order_id'] or '(none)'}",
    ]
    if record["appeal_contact_name"] or record["appeal_explanation"]:
        lines.extend([
            "",
            "Customer Appeal Details:",
            f"  Name: {record['appeal_contact_name']}",
            f"  Contact: {record['appeal_contact_info']}",
            f"  Order #: {record['appeal_order_number'] or '(not provided)'}",
            f"  Explanation: {record['appeal_explanation']}",
        ])
    body = "\n".join(lines)

    if send_fn is not None:
        send_fn(to_addr or "vendor@example.com", subject, body)
        return True

    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=20) as srv:
        srv.login(user, pw)
        srv.send_message(msg)
    return True


def record_incident(db_path: Path, payload: dict, remote_ip: str, *, email_fn=None) -> dict:
    event = str(payload.get("event") or "").strip()
    if event not in ("lockout_incident", "lockout_appeal"):
        raise ValueError("Unsupported incident event type")
    inc_id = str(payload.get("incident_id") or "").strip()[:64]
    code = str(payload.get("lockout_code") or "").strip()[:64]
    mid = str(payload.get("machine_id") or "").strip()[:64]
    if not inc_id or not code or not mid:
        raise ValueError("Missing required incident fields")

    copied = payload.get("copied_license") if isinstance(payload.get("copied_license"), dict) else {}
    appeal = payload.get("appeal") if isinstance(payload.get("appeal"), dict) else {}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rec = {
        "received_at": now,
        "remote_ip": str(remote_ip or "")[:64],
        "event": event,
        "incident_id": inc_id,
        "lockout_code": code,
        "machine_id": mid,
        "copied_machine_id": str(copied.get("licensed_machine_id") or "")[:64],
        "copied_licensee": str(copied.get("licensee") or "")[:120],
        "copied_order_id": str(copied.get("order_id") or "")[:80],
        "appeal_contact_name": str(appeal.get("contact_name") or "")[:120],
        "appeal_contact_info": str(appeal.get("contact_info") or "")[:160],
        "appeal_order_number": str(appeal.get("order_number") or "")[:80],
        "appeal_explanation": str(appeal.get("explanation") or "")[:1000],
    }

    init_db(db_path)
    with closing(sqlite3.connect(str(db_path), timeout=10)) as con, con:
        con.execute(
            """INSERT INTO received_incidents(
                   received_at, remote_ip, event, incident_id, lockout_code, machine_id,
                   copied_machine_id, copied_licensee, copied_order_id,
                   appeal_contact_name, appeal_contact_info, appeal_order_number,
                   appeal_explanation, raw_json
               ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                rec["received_at"],
                rec["remote_ip"],
                rec["event"],
                rec["incident_id"],
                rec["lockout_code"],
                rec["machine_id"],
                rec["copied_machine_id"],
                rec["copied_licensee"],
                rec["copied_order_id"],
                rec["appeal_contact_name"],
                rec["appeal_contact_info"],
                rec["appeal_order_number"],
                rec["appeal_explanation"],
                json.dumps(payload, separators=(",", ":"))[:8000],
            ),
        )
    try:
        send_vendor_alert_email(rec, send_fn=email_fn)
    except Exception as exc:
        log.warning("Vendor alert email failed for %s: %s", inc_id, exc)
    return rec


def make_handler(db_path: Path, email_fn=None):
    class ReceiverHandler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, obj: dict):
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/health":
                return self._send_json(200, {"ok": True})
            return self._send_json(404, {"error": "Not found"})

        def do_POST(self):
            if self.path != "/v1/license-incident":
                return self._send_json(404, {"error": "Not found"})
            try:
                size = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                return self._send_json(400, {"error": "Invalid Content-Length"})
            if size <= 0 or size > MAX_BODY_BYTES:
                return self._send_json(413, {"error": "Payload size out of range"})
            try:
                payload = json.loads(self.rfile.read(size).decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("JSON object required")
            except Exception:
                return self._send_json(400, {"error": "Invalid JSON"})
            xff = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            ip = xff or (self.client_address[0] if self.client_address else "")
            try:
                rec = record_incident(db_path, payload, ip, email_fn=email_fn)
            except ValueError as ex:
                return self._send_json(400, {"error": str(ex)})
            return self._send_json(200, {"ok": True, "incident_id": rec["incident_id"]})

        def log_message(self, fmt, *args):
            log.info("%s - %s", self.address_string(), fmt % args)

    return ReceiverHandler


def main() -> int:
    bind = os.getenv("VENDOR_INCIDENT_BIND", "127.0.0.1").strip()
    port = int(os.getenv("VENDOR_INCIDENT_PORT", "8899"))
    db_path = Path(os.getenv("VENDOR_INCIDENT_DB", str(DEFAULT_DB)))
    init_db(db_path)
    server = ThreadingHTTPServer((bind, port), make_handler(db_path))
    log.info("El Grande vendor incident receiver listening on http://%s:%d (DB: %s)", bind, port, db_path)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
