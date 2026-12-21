"""24/7 Seller-Financing Acquisition Autopilot runner (invoked every 15 minutes)."""

from __future__ import annotations

from datetime import datetime
import os
from typing import Any

from acquisitions import multichannel, notifier, offmarket, pursuer, scanner, store as acq_store
from core.logbook import get_logger

log = get_logger(__name__)


def _scan_needed(conn) -> bool:
    try:
        interval_h = max(1, int(str(os.environ.get("ACQ_SCAN_INTERVAL_HOURS", "6") or "6").strip()))
    except ValueError:
        interval_h = 6
    last = acq_store.last_scan_time(conn)
    if not last:
        return True
    try:
        age_h = (datetime.now() - datetime.fromisoformat(last)).total_seconds() / 3600.0
    except ValueError:
        return True
    if age_h >= interval_h:
        return True
    stats = acq_store.summary_stats(conn)
    if stats["queued"] == 0 and age_h >= 1.5:
        return True
    return False


def _run_phase(name: str, fn, default: dict[str, Any]) -> dict[str, Any]:
    try:
        return fn()
    except Exception as exc:
        log.warning("Acquisition autopilot phase %r failed cleanly: %s", name, exc)
        return {**default, "error": str(exc)}


def run_tick(conn=None, *, force_scan: bool = False) -> dict[str, Any]:
    """Run one complete 24/7 Acquisition Autopilot cycle with per-phase fault isolation:
      1. Check IMAP inbox for YES/NO replies, auto-answer buyer-bio screening, & alert owner.
      2. Send Daily Executive Owner Brief if due (once/day) & evaluate absentee-owner guardrails.
      3. Scan direct brokerages + multi-engine web (and off-market owners if enabled) & underwrite DSCR.
      4. Pursue queued/due Zero-Down & Seller-Financing opportunities via Email + SMS + Forms.
    """
    enabled = os.environ.get("ACQ_AUTOPILOT_ENABLED", "0").strip() == "1"
    if not enabled and not force_scan:
        return {"ok": True, "ran": False, "reason": "paused"}
    owns_conn = conn is None
    if conn is None:
        conn = acq_store.connect()
    try:
        replies = _run_phase("replies", lambda: notifier.check_replies_and_alert(conn), {"checked": 0, "matched": 0, "alerts": 0})
        digest = _run_phase("digest", lambda: notifier.send_daily_digest_if_due(conn), {"sent": False})
        guardrails = _run_phase("guardrails", lambda: notifier.check_guardrails_and_alert(conn), {"alerts": 0, "sent": False})
        scan_res: dict[str, Any] = {"found": 0, "new": 0}
        offmarket_res: dict[str, Any] = {"found": 0, "new": 0}
        if force_scan or _scan_needed(conn):
            scan_res = _run_phase("scan", lambda: scanner.run_brokerage_scan(conn), {"found": 0, "new": 0})
            if os.environ.get("ACQ_OFFMARKET_ENABLED", "0").strip() == "1":
                offmarket_res = _run_phase("offmarket", lambda: offmarket.run_offmarket_scan(conn), {"found": 0, "new": 0})
        pursue_res = _run_phase("pursue", lambda: pursuer.pursue_due_deals(conn), {"sent": 0, "skipped": 0, "errors": 0})
        sms_res = _run_phase("sms", lambda: multichannel.pursue_sms_deals(conn), {"sent": 0, "skipped": True, "errors": []})
        form_res = _run_phase("forms", lambda: multichannel.pursue_contact_forms(conn), {"submitted": 0, "skipped": True, "errors": []})
        return {
            "ok": True,
            "ran": True,
            "replies": replies,
            "digest": digest,
            "guardrails": guardrails,
            "scan": scan_res,
            "offmarket": offmarket_res,
            "pursue": pursue_res,
            "sms": sms_res,
            "forms": form_res,
        }
    finally:
        if owns_conn:
            conn.close()


def main() -> int:
    res = run_tick()
    log.info("Acquisition Autopilot tick: %s", res)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
