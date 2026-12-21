"""24/7 IMAP reply watcher, YES/NO deal classifier, and instant owner alerts (email + push)."""

from __future__ import annotations

from datetime import datetime, timedelta
import email as email_mod
from email.header import decode_header
from email.utils import parseaddr
import imaplib
import os
import re
from typing import Any

import httpx

from acquisitions import store as acq_store, treasury
from config import IMAP, OUTREACH_IDENTITY, SMTP
from core.logbook import get_logger
from sequencer import mailer

log = get_logger(__name__)

_OPT_OUT_RE = re.compile(
    r"\b(unsubscribe|remove\s+me|stop\s+emailing|do\s+not\s+contact|take\s+me\s+off|opt[\s-]+out)\b",
    re.I,
)
_DECLINED_RE = re.compile(
    r"\b(no\s+seller\s+financ|not\s+open\s+to\s+seller\s+financ|no\s+owner\s+financ|"
    r"cash\s+only|all[\s-]+cash\s+only|conventional\s+only|bank\s+financing\s+only|"
    r"already\s+sold|under\s+contract|off\s+the\s+market|no\s+longer\s+available|"
    r"not\s+interested|we[' ]?re\s+not\s+into\s+that|pass\s+on\s+this|seller\s+declined|"
    r"cannot\s+offer\s+terms|will\s+not\s+carry)\b",
    re.I,
)
_INTERESTED_RE = re.compile(
    r"\b(open\s+to\s+seller\s+financ|seller\s+financing\s+is\s+available|willing\s+to\s+carry|"
    r"owner\s+will\s+carry|land\s+contract\s+is\s+available|attached\s+is\s+the\s+nda|"
    r"sign\s+the\s+nda|here\s+is\s+the\s+cim|financials\s+attached|rent\s+roll|"
    r"let[' ]?s\s+talk|give\s+me\s+a\s+call|send\s+(?:an?\s+)?(?:loi|offer)|"
    r"yes[,]?\s+the\s+seller|yes[,]?\s+we\s+are\s+open|happy\s+to\s+discuss\s+terms|"
    r"zero[\s-]+down|0\s*%?\s*down|no\s+money\s+down|100\s*%\s*(?:seller|owner)\s+financ|down\s+payment\s+of|move\s+forward|paperwork)\b",
    re.I,
)
_INFO_RE = re.compile(
    r"\b(proof\s+of\s+funds|pof|buyer\s+profile|nda|confidentiality\s+agreement|"
    r"how\s+much\s+down|what\s+terms|experience|call\s+me|schedule\s+a\s+call|more\s+information)\b",
    re.I,
)


def classify_reply(subject: str, body: str) -> str:
    """Classify a broker/seller reply into interested | info_requested | declined | opt_out."""
    blob = f"{subject}\n{body}".strip()
    if _OPT_OUT_RE.search(blob):
        return "opt_out"
    if _DECLINED_RE.search(blob):
        return "declined"
    if _INTERESTED_RE.search(blob):
        return "interested"
    if _INFO_RE.search(blob):
        return "info_requested"
    # Short explicit "no" / "nope" / "sorry" fallback
    low = " ".join(str(body or "").lower().split())[:220]
    if re.search(r"^(?:no\b|nope\b|sorry,?\s+no\b|unfortunately\s+no\b)", low):
        return "declined"
    return "info_requested"


def _decode_header_str(raw: str | None) -> str:
    if not raw:
        return ""
    parts = []
    for chunk, enc in decode_header(raw):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _extract_plain_body(msg) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(part.get("Content-Disposition") or "").lower():
                payload = part.get_payload(decode=True)
                if payload:
                    return payload.decode(part.get_content_charset() or "utf-8", errors="replace").strip()
    payload = msg.get_payload(decode=True)
    if payload:
        return payload.decode(msg.get_content_charset() or "utf-8", errors="replace").strip()
    return ""


def send_owner_alert(deal: dict[str, Any], classification: str, reply_subject: str, reply_body: str) -> bool:
    """Notify the owner immediately via alert email + optional phone push URL (ntfy/webhook)."""
    alert_email = (
        os.environ.get("ACQ_ALERT_EMAIL", "").strip()
        or os.environ.get("ABD_OWNER_REPORT_TO", "").strip()
        or os.environ.get("SMTP_EMAIL", "").strip()
        or SMTP.get("email", "").strip()
    )
    push_url = os.environ.get("ACQ_PUSH_URL", "").strip()

    label_map = {
        "interested": "DEAL OPEN (SELLER FINANCING YES — READY FOR PAPERWORK)",
        "info_requested": "BROKER REPLIED (NEEDS INFO / NDA / CALL)",
        "declined": "DEAL DECLINED (NO SELLER FINANCING)",
        "opt_out": "BROKER OPTED OUT",
    }
    banner = label_map.get(classification, "DEAL REPLY RECEIVED")
    is_zd = bool(deal.get("zero_down"))
    zd_tag = "[ZERO-DOWN PRIORITY] " if is_zd else ""
    title = str(deal.get("title") or "Opportunity").strip()
    subject = f"[El Grande Acquisitions] {zd_tag}{banner}: {title[:65]}"
    body = (
        f"STATUS: {banner}\n"
        f"DEAL: {title}\n"
        f"TYPE: {deal.get('asset_type') or 'business'}\n"
        f"ASKING PRICE: {deal.get('asking_price') or 'Not listed'}\n"
        f"LOCATION: {deal.get('location') or '—'}\n"
        f"BROKER EMAIL: {deal.get('broker_email') or '—'}\n"
        f"BROKER PHONE: {deal.get('broker_phone') or '—'}\n"
        f"LISTING LINK: {deal.get('listing_url') or '—'}\n"
        f"\n--- THEIR REPLY ({reply_subject}) ---\n"
        f"{reply_body[:2500]}\n"
    )

    sent_any = False
    smtp_user = os.environ.get("SMTP_EMAIL", "").strip() or SMTP.get("email", "").strip()
    smtp_pass = os.environ.get("SMTP_APP_PASSWORD", "").strip() or SMTP.get("password", "").strip()
    if alert_email and smtp_user and smtp_pass:
        try:
            res = mailer.send_email(
                alert_email,
                subject,
                body + "\n---\nAutomated 24/7 El Grande Acquisition Alert.",
                dry_run=False,
            )
            if res.status == "sent":
                sent_any = True
                log.info("Sent owner acquisition alert (%s) to %s for %r", classification, alert_email, title)
            else:
                log.warning("Owner acquisition alert not delivered: %s", res.error or res.status)
        except Exception as exc:
            log.warning("Could not email owner acquisition alert: %s", exc)

    if push_url.startswith(("http://", "https://")):
        try:
            priority = "urgent" if (classification == "interested" and is_zd) else ("high" if classification == "interested" else "default")
            httpx.post(
                push_url,
                content=f"{banner}\n{title} ({deal.get('asking_price') or 'Price N/A'})\n{reply_body[:300]}".encode("utf-8"),
                headers={"Title": f"El Grande {zd_tag}{classification.upper()}".strip(), "Priority": priority},
                timeout=8.0,
            )
            sent_any = True
        except Exception as exc:
            log.warning("Could not send push notification to %s: %s", push_url, exc)
    return sent_any


def check_replies_and_alert(conn, *, lookback_days: int = 14) -> dict[str, int]:
    """Check connected IMAP inbox for broker/seller replies, classify YES/NO, and notify owner."""
    started = datetime.now().isoformat(timespec="seconds")
    user = os.environ.get("SMTP_EMAIL", "").strip() or SMTP.get("email", "").strip()
    pw = os.environ.get("SMTP_APP_PASSWORD", "").strip() or SMTP.get("password", "").strip()
    imap_host = os.environ.get("IMAP_HOST", "").strip() or IMAP.get("host") or "imap.gmail.com"
    imap_port = int(os.environ.get("IMAP_PORT", "") or IMAP.get("port") or 993)

    if not user or not pw:
        return {"checked": 0, "matched": 0, "alerts": 0}

    deals = acq_store.list_deals(conn, limit=500)
    by_email: dict[str, dict[str, Any]] = {}
    by_msgid: dict[str, dict[str, Any]] = {}
    for d in deals:
        em = str(d.get("broker_email") or "").strip().lower()
        if em and d.get("stage") in ("pursuing", "queued", "info_requested"):
            by_email[em] = d
        mid = str(d.get("last_message_id") or "").strip()
        if mid:
            by_msgid[mid] = d

    if not by_email and not by_msgid:
        return {"checked": 0, "matched": 0, "alerts": 0}

    checked = matched = alerts = 0
    since_str = (datetime.now() - timedelta(days=max(1, int(lookback_days)))).strftime("%d-%b-%Y")
    try:
        with imaplib.IMAP4_SSL(imap_host, imap_port, timeout=15) as box:
            box.login(user, pw)
            box.select("INBOX")
            typ, data = box.search(None, "SINCE", since_str)
            if typ != "OK" or not data or not data[0]:
                return {"checked": 0, "matched": 0, "alerts": 0}
            msg_nums = data[0].split()[-120:]
            for num in msg_nums:
                typ2, msg_data = box.fetch(num, "(RFC822)")
                if typ2 != "OK" or not msg_data or not msg_data[0]:
                    continue
                raw_bytes = msg_data[0][1]
                if not isinstance(raw_bytes, bytes):
                    continue
                checked += 1
                msg = email_mod.message_from_bytes(raw_bytes)
                msg_id = str(msg.get("Message-ID") or "").strip()
                if msg_id and acq_store.has_seen_inbound_message(conn, msg_id):
                    continue
                sender_email = parseaddr(msg.get("From") or "")[1].strip().lower()
                if not sender_email or sender_email == user.lower():
                    continue
                in_reply_to = str(msg.get("In-Reply-To") or "").strip()
                references = str(msg.get("References") or "").strip()

                deal = None
                if in_reply_to and in_reply_to in by_msgid:
                    deal = by_msgid[in_reply_to]
                else:
                    for ref in references.split():
                        if ref.strip() in by_msgid:
                            deal = by_msgid[ref.strip()]
                            break
                if deal is None and sender_email in by_email:
                    deal = by_email[sender_email]
                if deal is None:
                    continue

                subj = _decode_header_str(msg.get("Subject"))
                body = _extract_plain_body(msg)
                classification = classify_reply(subj, body)
                maybe_send_screening_reply(conn, deal, classification, subj, body, msg_id)
                alerted = send_owner_alert(deal, classification, subj, body)
                acq_store.record_inbound_reply(
                    conn,
                    int(deal["id"]),
                    subject=subj,
                    body=body,
                    message_id=msg_id or f"imap-{num.decode('ascii', 'ignore')}-{sender_email}",
                    classification=classification,
                    alerted=alerted,
                )
                matched += 1
                alerts += int(alerted)
    except Exception as exc:
        log.warning("IMAP acquisition reply check failed: %s", exc)
        acq_store.record_run(
            conn,
            kind="replies",
            outcome="error",
            detail=str(exc),
            started_at=started,
            ended_at=datetime.now().isoformat(timespec="seconds"),
        )
        return {"checked": checked, "matched": matched, "alerts": alerts}

    if matched:
        acq_store.record_run(
            conn,
            kind="replies",
            replies_count=matched,
            alerts_count=alerts,
            outcome="ok",
            started_at=started,
            ended_at=datetime.now().isoformat(timespec="seconds"),
        )
    return {"checked": checked, "matched": matched, "alerts": alerts}


_SCREENING_BIO_RE = re.compile(
    r"\b(buyer\s+profile|buyer\s+bio|tell\s+me\s+(?:more\s+)?about\s+(?:you|your\s+company)|"
    r"acquisition\s+criteria|what\s+are\s+you\s+looking\s+for|background|experience|who\s+is\s+the\s+buyer)\b",
    re.I,
)


def maybe_send_screening_reply(
    conn,
    deal: dict[str, Any],
    classification: str,
    reply_subject: str,
    reply_body: str,
    reply_msg_id: str = "",
) -> bool:
    """Automatically answer routine broker buyer-bio/criteria screening questions when ACQ_AUTO_SCREEN_REPLY=1."""
    if os.environ.get("ACQ_AUTO_SCREEN_REPLY", "0").strip() != "1":
        return False
    if classification != "info_requested":
        return False
    if deal.get("auto_replied_at"):
        return False
    if not _SCREENING_BIO_RE.search(f"{reply_subject}\n{reply_body}"):
        return False
    to_addr = str(deal.get("broker_email") or "").strip()
    if not to_addr:
        return False

    name = os.environ.get("OUTREACH_FROM_NAME", "").strip() or OUTREACH_IDENTITY.get("from_name") or "Isaiah Tomey"
    title = os.environ.get("OUTREACH_TITLE", "").strip() or OUTREACH_IDENTITY.get("title") or "Owner / Managing Member"
    company = os.environ.get("OUTREACH_BUSINESS_NAME", "").strip() or OUTREACH_IDENTITY.get("business_name") or "Tomey General Company LLC"
    phone = os.environ.get("OUTREACH_PHONE", "").strip() or OUTREACH_IDENTITY.get("phone") or ""
    email = os.environ.get("OUTREACH_CONTACT_EMAIL", "").strip() or os.environ.get("SMTP_EMAIL", "").strip() or OUTREACH_IDENTITY.get("email") or ""
    regions = os.environ.get("ACQ_REGIONS", "Michigan, Midwest").strip() or "Michigan, Midwest"

    subj = reply_subject if reply_subject.lower().startswith("re:") else f"Re: {reply_subject or deal.get('title', 'Acquisition Inquiry')}"
    body = (
        f"Hi {deal.get('broker_name') or 'there'},\n\n"
        f"Thanks for getting back to me! Here is a quick snapshot of our buyer profile:\n\n"
        f"- Acquiring Entity: {company} (Direct principal buyer — no outside committee delays)\n"
        f"- Principal: {name}, {title}\n"
        f"- Focus: Cash-flowing operating businesses and income-producing real estate in {regions}\n"
        f"- Preferred Structure: Zero-down / 100% seller financing or flexible owner-carryback terms so the seller receives dependable monthly income and a smooth transition\n\n"
        f"Please send over the NDA and financial summary (P&L / tax returns / rent roll) whenever you're ready, and I will review and turn around our next steps right away.\n\n"
        f"Best regards,\n{name}\n{title}, {company}\n"
        + (" | ".join(p for p in (phone, email) if p))
    )
    try:
        res = mailer.send_email(to_addr, subj, body, dry_run=False, in_reply_to=reply_msg_id or None)
        if res.status == "sent":
            acq_store.record_auto_reply(conn, int(deal["id"]), subj, body, message_id=res.message_id or "")
            log.info("Auto-sent buyer profile screening reply to %s for %r", to_addr, deal.get("title"))
            return True
    except Exception as exc:
        log.warning("Auto-screening reply failed for %s: %s", to_addr, exc)
    return False


def send_daily_digest(conn) -> dict[str, Any]:
    """Send a concise executive daily owner brief via email + optional push notification."""
    started = datetime.now().isoformat(timespec="seconds")
    stats = acq_store.summary_stats(conn)
    subs = acq_store.subsidiary_summary(conn)
    tsum = treasury.treasury_summary(conn)
    g_alerts = treasury.evaluate_guardrails(conn)
    ready_deals = acq_store.list_deals(conn, stage="interested", limit=10)
    zd_deals = acq_store.list_deals(conn, zero_down_only=True, limit=5)

    alert_email = (
        os.environ.get("ACQ_ALERT_EMAIL", "").strip()
        or os.environ.get("ABD_OWNER_REPORT_TO", "").strip()
        or os.environ.get("SMTP_EMAIL", "").strip()
        or SMTP.get("email", "").strip()
    )
    push_url = os.environ.get("ACQ_PUSH_URL", "").strip()
    smtp_user = os.environ.get("SMTP_EMAIL", "").strip() or SMTP.get("email", "").strip()
    smtp_pass = os.environ.get("SMTP_APP_PASSWORD", "").strip() or SMTP.get("password", "").strip()

    ready_lines = [
        f"  - {d['title']} ({d.get('asking_price') or 'Price N/A'} | DSCR {d.get('dscr') or 0:.2f}x | {d.get('broker_phone') or d.get('broker_email') or 'No contact'})"
        for d in ready_deals
    ] or ["  - None yet — 24/7 Autopilot is actively scanning and pursuing."]

    zd_lines = [
        f"  - {d['title']} ({d.get('asking_price') or 'Price N/A'} | {d.get('underwrite_verdict') or 'NEEDS_FINANCIALS'} | {d.get('stage')})"
        for d in zd_deals
    ] or ["  - None queued yet."]

    subject = (
        f"[El Grande Daily Brief] {stats['interested']} Ready for Paperwork · "
        f"{stats['zero_down']} Zero-Down · {stats['cash_flow_positive']} Cash-Flow+"
    )
    body = (
        f"TOMEY GENERAL COMPANY — DAILY 24/7 ACQUISITIONS & HOLDING BRIEF\n"
        f"Date: {datetime.now().strftime('%A, %B %d, %Y')}\n\n"
        f"PIPELINE SNAPSHOT:\n"
        f"- Ready for Paperwork (YES): {stats['interested']}\n"
        f"- Zero-Down Priority Targets: {stats['zero_down']}\n"
        f"- Day-1 Cash-Flow Positive (DSCR >= 1.25x): {stats['cash_flow_positive']}\n"
        f"- Active Pursuing: {stats['pursuing']}  |  Queued: {stats['queued']}  |  Declined: {stats['declined']}\n"
        f"- Outreach Sent Today: {stats['sent_today']} emails  |  Total SMS: {stats['sms_sent']}  |  Total Forms: {stats['forms_submitted']}\n\n"
        f"HOLDING COMPANY SUBSIDIARIES ({subs['count']} active):\n"
        f"- Combined Monthly Revenue: ${subs['monthly_revenue']:,}\n"
        f"- Combined Monthly Net Cash Flow: ${subs['monthly_net']:,}/mo\n"
        f"- Active Seller Notes: {tsum['active_notes_count']} (${tsum['monthly_notes_total']:,}/mo)  |  True Free Cash Flow: ${tsum['true_free_cash_flow']:,}/mo\n"
        f"- Combined Cash Reserves: ${subs['cash_reserve']:,}  |  Avg Autonomy: {subs['avg_autonomy']}/10  |  Guardrail Flags: {len(g_alerts)}\n\n"
        f"DEALS READY FOR YOUR SIGNATURE / PAPERWORK:\n" + "\n".join(ready_lines) + "\n\n"
        f"TOP ZERO-DOWN PRIORITY TARGETS:\n" + "\n".join(zd_lines) + "\n"
    )

    sent = False
    if alert_email and smtp_user and smtp_pass:
        try:
            res = mailer.send_email(alert_email, subject, body, dry_run=False)
            sent = res.status == "sent"
        except Exception as exc:
            log.warning("Could not send daily acquisition digest email: %s", exc)
    if push_url.startswith(("http://", "https://")):
        try:
            httpx.post(
                push_url,
                content=f"Daily Brief: {stats['interested']} YES | {stats['zero_down']} Zero-Down | {stats['sent_today']} sent today | Subs Net ${subs['monthly_net']:,}/mo".encode("utf-8"),
                headers={"Title": "El Grande Daily Brief", "Priority": "default"},
                timeout=8.0,
            )
            sent = True
        except Exception as exc:
            log.warning("Could not push daily digest: %s", exc)

    acq_store.record_run(
        conn,
        kind="digest",
        alerts_count=1 if sent else 0,
        outcome="ok" if sent else "skipped",
        detail="Daily executive owner brief",
        started_at=started,
        ended_at=datetime.now().isoformat(timespec="seconds"),
    )
    return {"sent": sent, "subject": subject}


def send_daily_digest_if_due(conn) -> dict[str, Any]:
    """Send the daily owner brief once per calendar day once ACQ_DIGEST_HOUR is reached."""
    if os.environ.get("ACQ_DIGEST_ENABLED", "1").strip() == "0":
        return {"sent": False, "reason": "disabled"}
    target_hour = max(0, min(23, int(os.environ.get("ACQ_DIGEST_HOUR", "8") or "8")))
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    if now.hour < target_hour:
        return {"sent": False, "reason": "before_hour"}
    if acq_store.last_digest_date(conn) == today:
        return {"sent": False, "reason": "already_sent_today"}
    return send_daily_digest(conn)


def check_guardrails_and_alert(conn, *, force: bool = False) -> dict[str, Any]:
    """Management-by-exception watchdog: notify owner ONLY when critical/warning red lines fire."""
    if not force and os.environ.get("ACQ_GUARDRAILS_ENABLED", "1").strip() == "0":
        return {"alerts": 0, "sent": False, "reason": "disabled"}
    today = datetime.now().strftime("%Y-%m-%d")
    if not force and acq_store.last_guardrail_alert_date(conn) == today:
        return {"alerts": 0, "sent": False, "reason": "already_alerted_today"}

    all_alerts = treasury.evaluate_guardrails(conn)
    actionable = [a for a in all_alerts if a["severity"] in ("critical", "warning")]
    if not actionable:
        return {"alerts": 0, "sent": False, "reason": "all_clear"}

    started = datetime.now().isoformat(timespec="seconds")
    alert_email = (
        os.environ.get("ACQ_ALERT_EMAIL", "").strip()
        or os.environ.get("ABD_OWNER_REPORT_TO", "").strip()
        or os.environ.get("SMTP_EMAIL", "").strip()
        or SMTP.get("email", "").strip()
    )
    push_url = os.environ.get("ACQ_PUSH_URL", "").strip()
    smtp_user = os.environ.get("SMTP_EMAIL", "").strip() or SMTP.get("email", "").strip()
    smtp_pass = os.environ.get("SMTP_APP_PASSWORD", "").strip() or SMTP.get("password", "").strip()

    lines = [f"[{a['severity'].upper()}] {a['title']}\n  -> {a['detail']}" for a in actionable]
    subject = f"[El Grande Guardrail Alert] {len(actionable)} Red-Line Item(s) Need Attention"
    body = (
        "TOMEY GENERAL COMPANY — ABSENTEE-OWNER GUARDRAIL WATCHDOG\n\n"
        + "\n\n".join(lines)
        + "\n\n---\nAutomated management-by-exception alert from El Grande Acquisitions."
    )

    sent = False
    if alert_email and smtp_user and smtp_pass:
        try:
            res = mailer.send_email(alert_email, subject, body, dry_run=False)
            sent = res.status == "sent"
        except Exception as exc:
            log.warning("Guardrail email alert failed: %s", exc)
    if push_url.startswith(("http://", "https://")):
        try:
            has_crit = any(a["severity"] == "critical" for a in actionable)
            httpx.post(
                push_url,
                content="\n".join(a["title"] for a in actionable[:4]).encode("utf-8"),
                headers={"Title": f"El Grande: {len(actionable)} Red-Line Alert(s)", "Priority": "urgent" if has_crit else "high"},
                timeout=8.0,
            )
            sent = True
        except Exception as exc:
            log.warning("Guardrail push failed: %s", exc)

    acq_store.record_run(
        conn,
        kind="guardrails",
        alerts_count=len(actionable) if sent else 0,
        outcome="ok" if sent else "skipped",
        detail="; ".join(a["title"] for a in actionable[:3])[:300],
        started_at=started,
        ended_at=datetime.now().isoformat(timespec="seconds"),
    )
    return {"alerts": len(actionable), "sent": sent, "items": actionable}
