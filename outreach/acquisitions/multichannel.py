"""Multi-channel acquisition pursuit: Twilio SMS follow-ups & non-CAPTCHA broker contact-form submission."""

from __future__ import annotations

from datetime import datetime
import os
import re
from typing import Any
from urllib.parse import urljoin

import httpx

from acquisitions import pursuer, store as acq_store
from config import OUTREACH_IDENTITY
from core.logbook import get_logger

log = get_logger(__name__)

_CAPTCHA_RE = re.compile(r"(recaptcha|hcaptcha|turnstile|cf-challenge|g-recaptcha|captcha)", re.I)


def _normalize_us_e164(phone: str) -> str:
    digits = re.sub(r"\D", "", str(phone or ""))
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    if 10 <= len(digits) <= 15 and str(phone).strip().startswith("+"):
        return "+" + digits
    return ""


def compose_sms(deal: dict[str, Any]) -> str:
    """Compose a concise, respectful seller-financing SMS inquiry under 300 chars."""
    name = os.environ.get("OUTREACH_FROM_NAME", "").strip() or OUTREACH_IDENTITY.get("from_name") or "Isaiah Tomey"
    company = os.environ.get("OUTREACH_BUSINESS_NAME", "").strip() or OUTREACH_IDENTITY.get("business_name") or "Tomey General Company"
    title = str(deal.get("title") or "your listing").strip()[:65]
    return (
        f"Hi, this is {name} w/ {company}. Reaching out about {title}. "
        f"Is the seller open to zero-down / seller financing? Happy to sign an NDA today. Reply STOP to opt out."
    )[:300]


def send_twilio_sms(to_phone: str, body: str) -> tuple[bool, str]:
    """Send one SMS via configured Twilio REST credentials."""
    sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
    token = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
    from_num = _normalize_us_e164(os.environ.get("TWILIO_FROM_NUMBER", "").strip())
    to_e164 = _normalize_us_e164(to_phone)
    if not (sid and token and from_num):
        return False, "Twilio SMS credentials not configured in Settings"
    if not to_e164:
        return False, "Invalid broker phone number"
    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    try:
        resp = httpx.post(
            url,
            data={"From": from_num, "To": to_e164, "Body": body},
            auth=(sid, token),
            timeout=12.0,
        )
        if resp.status_code in (200, 201):
            payload = resp.json() if "json" in (resp.headers.get("content-type") or "") else {}
            return True, str(payload.get("sid") or "sent")
        return False, f"Twilio HTTP {resp.status_code}: {resp.text[:160]}"
    except Exception as exc:
        return False, str(exc)


def pursue_sms_deals(conn, *, max_sms: int = 8) -> dict[str, Any]:
    """Send polite one-time SMS follow-ups for deals with a broker phone when ACQ_SMS_ENABLED=1."""
    if os.environ.get("ACQ_SMS_ENABLED", "0").strip() != "1":
        return {"sent": 0, "skipped": True, "errors": []}
    started = datetime.now().isoformat(timespec="seconds")
    zd_only = os.environ.get("ACQ_ZERO_DOWN_ONLY", "0").strip() == "1"
    skip_over = os.environ.get("ACQ_SKIP_OVERPRICED", "0").strip() == "1"
    due = acq_store.deals_due_for_sms(conn, limit=max_sms, zero_down_only=zd_only, skip_overpriced=skip_over)
    sent = 0
    errors: list[str] = []
    for deal in due:
        body = compose_sms(deal)
        ok, info = send_twilio_sms(str(deal.get("broker_phone") or ""), body)
        if ok:
            acq_store.record_sms_sent(conn, int(deal["id"]), body, sid=info)
            sent += 1
        else:
            errors.append(f"{deal.get('title')}: {info}")
    if sent or errors:
        acq_store.record_run(
            conn,
            kind="sms",
            sent_count=sent,
            outcome="ok" if not errors else "partial",
            detail="; ".join(errors)[:300],
            started_at=started,
            ended_at=datetime.now().isoformat(timespec="seconds"),
        )
    return {"sent": sent, "skipped": False, "errors": errors}


def submit_broker_contact_form(deal: dict[str, Any]) -> tuple[bool, str]:
    """Inspect and submit a standard non-CAPTCHA HTML broker inquiry form."""
    form_url = str(deal.get("contact_form_url") or deal.get("listing_url") or "").strip()
    if not form_url.startswith(("http://", "https://")):
        return False, "No form URL"

    sender_name = os.environ.get("OUTREACH_FROM_NAME", "").strip() or OUTREACH_IDENTITY.get("from_name") or "Isaiah Tomey"
    sender_email = os.environ.get("OUTREACH_CONTACT_EMAIL", "").strip() or os.environ.get("SMTP_EMAIL", "").strip() or OUTREACH_IDENTITY.get("email") or ""
    sender_phone = os.environ.get("OUTREACH_PHONE", "").strip() or OUTREACH_IDENTITY.get("phone") or ""
    if not sender_email:
        return False, "Configure your contact/SMTP email in Settings first"

    _, inquiry_body = pursuer.compose_inquiry(deal, step=1)
    try:
        with httpx.Client(timeout=14.0, follow_redirects=True) as client:
            r = client.get(form_url, headers={"User-Agent": "Mozilla/5.0 ElGrande/0.20"})
            if r.status_code >= 400:
                return False, f"Form page returned HTTP {r.status_code}"
            page = r.text
            if _CAPTCHA_RE.search(page):
                return False, "Skipped CAPTCHA-protected broker form"
            form_m = re.search(r"<form\b([^>]*)>(.*?)</form>", page, re.I | re.S)
            if not form_m:
                return False, "No HTML contact form found on page"
            attrs, inner = form_m.group(1), form_m.group(2)
            act_m = re.search(r'action=["\']([^"\']*)["\']', attrs, re.I)
            action_url = urljoin(str(r.url), act_m.group(1)) if act_m and act_m.group(1).strip() else str(r.url)

            payload: dict[str, str] = {}
            for inp in re.finditer(r"<(?:input|textarea)\b([^>]*)>", inner, re.I):
                a = inp.group(1)
                nm_m = re.search(r'name=["\']([^"\']+)["\']', a, re.I)
                if not nm_m:
                    continue
                fname = nm_m.group(1)
                low = fname.lower()
                typ_m = re.search(r'type=["\']([^"\']+)["\']', a, re.I)
                ftype = (typ_m.group(1) if typ_m else "text").lower()
                val_m = re.search(r'value=["\']([^"\']*)["\']', a, re.I)
                if ftype == "hidden":
                    payload[fname] = val_m.group(1) if val_m else ""
                elif ftype in ("submit", "button", "reset", "file", "image"):
                    continue
                elif "email" in low or ftype == "email":
                    payload[fname] = sender_email
                elif "phone" in low or "tel" in low or ftype == "tel":
                    payload[fname] = sender_phone or "000-000-0000"
                elif "first" in low:
                    payload[fname] = sender_name.split()[0]
                elif "last" in low:
                    parts = sender_name.split()
                    payload[fname] = parts[-1] if len(parts) > 1 else "Tomey"
                elif "name" in low:
                    payload[fname] = sender_name
                elif any(k in low for k in ("msg", "message", "comment", "note", "inquir", "body", "question")):
                    payload[fname] = inquiry_body[:1500]
                elif "subject" in low:
                    payload[fname] = f"Zero-Down Seller-Financing Inquiry — {deal.get('title', '')[:60]}"
            if not any(v == sender_email for v in payload.values()):
                return False, "Form does not expose a standard email/inquiry field"
            post_r = client.post(action_url, data=payload, headers={"User-Agent": "Mozilla/5.0 ElGrande/0.20", "Referer": str(r.url)})
            if post_r.status_code < 400:
                return True, f"Submitted inquiry form at {action_url}"
            return False, f"Form POST returned HTTP {post_r.status_code}"
    except Exception as exc:
        return False, str(exc)


def pursue_contact_forms(conn, *, max_forms: int = 4) -> dict[str, Any]:
    """Submit non-CAPTCHA broker inquiry forms for email-less deals when ACQ_FORM_SUBMIT_ENABLED=1."""
    if os.environ.get("ACQ_FORM_SUBMIT_ENABLED", "0").strip() != "1":
        return {"submitted": 0, "skipped": True, "errors": []}
    started = datetime.now().isoformat(timespec="seconds")
    zd_only = os.environ.get("ACQ_ZERO_DOWN_ONLY", "0").strip() == "1"
    skip_over = os.environ.get("ACQ_SKIP_OVERPRICED", "0").strip() == "1"
    due = acq_store.deals_due_for_form_submit(conn, limit=max_forms, zero_down_only=zd_only, skip_overpriced=skip_over)
    submitted = 0
    errors: list[str] = []
    for deal in due:
        ok, detail = submit_broker_contact_form(deal)
        if ok:
            acq_store.record_form_submitted(conn, int(deal["id"]), str(deal.get("contact_form_url") or ""), note=detail)
            submitted += 1
        else:
            errors.append(f"{deal.get('title')}: {detail}")
    if submitted or errors:
        acq_store.record_run(
            conn,
            kind="forms",
            sent_count=submitted,
            outcome="ok" if not errors else "partial",
            detail="; ".join(errors)[:300],
            started_at=started,
            ended_at=datetime.now().isoformat(timespec="seconds"),
        )
    return {"submitted": submitted, "skipped": False, "errors": errors}
