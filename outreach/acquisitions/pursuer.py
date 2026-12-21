"""Automated seller-financing acquisition inquiry composer & paced SMTP sender."""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from acquisitions import store as acq_store
from config import OUTREACH_IDENTITY
from core.logbook import get_logger
from sequencer import mailer

log = get_logger(__name__)

DEFAULT_ACQ_TEMPLATE = """Hi {broker_greeting},

This is {sender_name}, {sender_title} of {company}. We are actively acquiring {asset_label} opportunities{location_phrase} and came across {deal_title}{price_phrase}.

We are specifically looking to acquire with zero-down / 100% seller financing (or flexible owner-carryback creative terms){terms_phrase} so the seller gets steady monthly income and a clean, direct closing without bank delays.

Could you let me know if the seller is open to zero-down seller financing (or owner-carry terms) and send over the NDA, financial summary (CIM / P&L / rent roll), or preferred next steps? If seller financing is off the table, a quick "no" is totally fine so I don't clutter your inbox.

Thank you for your time — hope to hear back soon.

Best regards,
{sender_name}
{sender_title}, {company}
{contact_line}"""



DEFAULT_REAL_ESTATE_TEMPLATE = """Hi {broker_greeting},

This is {sender_name}, {sender_title} of {company}. We are a local Michigan buyer actively acquiring rental and income-producing real estate{location_phrase} and came across {deal_title}{price_phrase}.

We are specifically looking to purchase on a Michigan Land Contract / 100% seller-financed structure (or flexible owner-carry terms){terms_phrase} so the owner receives steady monthly income, potential capital-gains tax deferral, and a clean closing through a local title company without bank financing delays. We plan to hold the property long-term and work with local property management to keep it well maintained and occupied.

Could you let me know if the seller is open to a land contract or seller-financed terms, and share any rent roll, property tax/expense info, or preferred next steps? If seller financing is off the table, a quick "no" is totally fine so I don't clutter your inbox.

Thank you for your time — hope to hear back soon.

Best regards,
{sender_name}
{sender_title}, {company}
{contact_line}"""


DEFAULT_OFFMARKET_TEMPLATE = """Hi {broker_greeting},

This is {sender_name}, {sender_title} of {company}. I'm reaching out owner-to-owner — not as a broker — because we admire the local business you've built ({deal_title}{location_phrase}).

If you have ever thought about stepping back or retiring over the next 1 to 3 years, {company} acquires established local businesses directly (with zero broker commissions) and can structure a clean seller-financed retirement buyout so you receive dependable monthly income while we keep your reputation and team taken care of.

No pressure at all — if you'd ever be open to a confidential 10-minute conversation, just reply here. If you're not planning to sell anytime soon, a quick "not right now" is completely fine and I won't bother you.

Wishing you continued success,
{sender_name}
{sender_title}, {company}
{contact_line}"""


DEFAULT_FOLLOWUP_STEP2_TEMPLATE = """Hi {broker_greeting},

Quick follow-up on my note from earlier this week about {deal_title}{location_phrase}. {company} is actively closing seller-financed {asset_label} acquisitions (including zero-down / flexible owner-carry structures) so sellers get steady monthly income without bank underwriting delays.

If the seller is open to owner-carry terms, could you send over the NDA and summary financials (CIM / P&L / rent roll)?

Thanks,
{sender_name}
{sender_title}, {company}
{contact_line}"""

DEFAULT_FOLLOWUP_STEP3_TEMPLATE = """Hi {broker_greeting},

Last quick check-in on {deal_title} so I don't clutter your inbox. If seller financing / owner-carry is off the table or the deal is already under contract, no problem at all — I'll close this file on my end.

If terms are still on the table now or down the road, just reply anytime and we can move straight to NDA.

Best regards,
{sender_name}
{sender_title}, {company}
{contact_line}"""

DEFAULT_OFFMARKET_STEP2_TEMPLATE = """Hi {broker_greeting},

Just floating my earlier note back to the top regarding {deal_title}{location_phrase}. As a local buyer (not a broker), {company} structures confidential, zero-commission seller-financed retirement buyouts designed to keep your team, customers, and reputation intact while paying you dependable monthly income.

Even if an exit is 1 to 3 years out, I'd be glad to have a brief, no-obligation 10-minute conversation whenever it's convenient.

Best,
{sender_name}
{sender_title}, {company}
{contact_line}"""

DEFAULT_OFFMARKET_STEP3_TEMPLATE = """Hi {broker_greeting},

Final brief note so I respect your time — I won't follow up again unless you'd like to talk. If you ever decide to explore a quiet, direct-to-owner transition for {deal_title} without broker fees, please keep my contact info handy and reach out anytime.

Wishing you and your team continued success,
{sender_name}
{sender_title}, {company}
{contact_line}"""

DEFAULT_FOLLOWUP_TEMPLATE = DEFAULT_FOLLOWUP_STEP2_TEMPLATE


def template_path() -> Path:
    """Path to the user-customizable multi-line seller-financing offer template."""
    env_file = os.environ.get("OUTLEAD_ENV_FILE", "").strip()
    base = Path(env_file).parent if env_file else (Path.home() / ".config" / "el-grande")
    return base / "acquisition-template.txt"


def load_template() -> str:
    """Load saved custom seller-financing template, env override, or default."""
    path = template_path()
    try:
        if path.is_file():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
    except OSError:
        pass
    env_tpl = os.environ.get("ACQ_EMAIL_TEMPLATE", "").strip()
    return env_tpl or DEFAULT_ACQ_TEMPLATE


def save_template(text: str) -> Path:
    """Persist multi-line offer template atomically with strict 0600 permissions."""
    cleaned = str(text or "").replace("\r\n", "\n").strip()
    path = template_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    if not cleaned:
        if path.exists():
            path.unlink()
        return path
    fd, tmp = tempfile.mkstemp(prefix=".acq-tpl-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(cleaned + "\n")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path


def compose_inquiry(deal: dict[str, Any], *, step: int = 1) -> tuple[str, str]:
    """Compose a sharp, direct seller-financing acquisition email for a listing."""
    sender_name = os.environ.get("OUTREACH_FROM_NAME", "").strip() or OUTREACH_IDENTITY.get("from_name") or "Isaiah Tomey"
    sender_title = os.environ.get("OUTREACH_TITLE", "").strip() or OUTREACH_IDENTITY.get("title") or "Owner / Managing Member"
    company = os.environ.get("OUTREACH_BUSINESS_NAME", "").strip() or OUTREACH_IDENTITY.get("business_name") or "Tomey General Company LLC"
    phone = os.environ.get("OUTREACH_PHONE", "").strip() or OUTREACH_IDENTITY.get("phone") or ""
    email = os.environ.get("OUTREACH_CONTACT_EMAIL", "").strip() or os.environ.get("SMTP_EMAIL", "").strip() or OUTREACH_IDENTITY.get("email") or ""
    website = os.environ.get("OUTREACH_WEBSITE", "").strip() or OUTREACH_IDENTITY.get("website") or ""

    contact_parts = [p for p in (phone, email, website) if p]
    contact_line = " | ".join(contact_parts)

    broker_name = str(deal.get("broker_name") or "").strip()
    broker_greeting = broker_name if broker_name else "there"
    is_re = str(deal.get("asset_type") or "").strip().lower() == "real_estate"
    asset_label = "commercial / rental real estate" if deal.get("asset_type") == "real_estate" else "business"
    deal_title = str(deal.get("title") or "your listing").strip()
    loc = str(deal.get("location") or "").strip()
    location_phrase = f" in {loc}" if loc else ""
    price = str(deal.get("asking_price") or "").strip()
    price_phrase = f" (listed at {price})" if price else ""
    signals = str(deal.get("financing_signals") or "").strip()
    terms_phrase = f" (we noted {signals} on the listing)" if signals else ""

    is_offmarket = str(deal.get("platform") or "") == "off-market-direct"
    if step <= 1:
        if is_offmarket:
            tpl = DEFAULT_OFFMARKET_TEMPLATE
            subject = f"Confidential Owner-to-Owner Inquiry — {deal_title[:65]}"
        elif is_re and not template_path().is_file() and not os.environ.get("ACQ_EMAIL_TEMPLATE", "").strip():
            tpl = DEFAULT_REAL_ESTATE_TEMPLATE
            subject = f"Land Contract / Seller-Financing Buyer Inquiry — {deal_title[:66]}"
        else:
            tpl = load_template()
            subject = (
                f"Land Contract / Seller-Financing Buyer Inquiry — {deal_title[:66]}"
                if is_re
                else f"Seller-Financing Buyer Inquiry — {deal_title[:72]}"
            )
    elif step == 2:
        if is_offmarket:
            tpl = DEFAULT_OFFMARKET_STEP2_TEMPLATE
            subject = f"Re: Confidential Owner-to-Owner Inquiry — {deal_title[:65]}"
        else:
            tpl = DEFAULT_FOLLOWUP_STEP2_TEMPLATE
            subject = f"Re: Seller-Financing Buyer Inquiry — {deal_title[:72]}"
    else:
        if is_offmarket:
            tpl = DEFAULT_OFFMARKET_STEP3_TEMPLATE
            subject = f"Closing the loop — {deal_title[:68]}"
        else:
            tpl = DEFAULT_FOLLOWUP_STEP3_TEMPLATE
            subject = f"Final check-in — Seller financing for {deal_title[:68]}"

    fields = {
        "broker_greeting": broker_greeting,
        "sender_name": sender_name,
        "sender_title": sender_title,
        "company": company,
        "asset_label": asset_label,
        "deal_title": deal_title,
        "location": loc,
        "location_phrase": location_phrase,
        "asking_price": price,
        "price_phrase": price_phrase,
        "terms_phrase": terms_phrase,
        "listing_url": str(deal.get("listing_url") or "").strip(),
        "contact_line": contact_line,
    }

    def _safe_replace(match: re.Match) -> str:
        key = match.group(1)
        return str(fields.get(key, match.group(0)))

    body = re.sub(r"\{([a-z_]+)\}", _safe_replace, tpl).strip()
    if deal.get("listing_url") and deal["listing_url"] not in body:
        body += f"\n\nListing reference: {deal['listing_url']}"
    body += "\n\n---\nReply NO or UNSUBSCRIBE if seller financing is not available and we will close this inquiry immediately."
    return subject, body


def pursue_due_deals(conn, *, dry_run: bool = False, max_sends: int | None = None) -> dict[str, Any]:
    """Send paced seller-financing acquisition inquiries for queued/due deals."""
    started = datetime.now().isoformat(timespec="seconds")
    daily_cap = int(os.environ.get("ACQ_DAILY_SEND_CAP", "15") or "15")
    sent_today = acq_store.sent_today_count(conn)
    remaining = max(0, daily_cap - sent_today)
    if max_sends is not None:
        remaining = min(remaining, max(0, int(max_sends)))
    if remaining <= 0:
        return {"sent": 0, "skipped_cap": True, "errors": []}

    zero_down_only = os.environ.get("ACQ_ZERO_DOWN_ONLY", "0").strip() == "1"
    skip_overpriced = os.environ.get("ACQ_SKIP_OVERPRICED", "0").strip() == "1"
    fup_enabled = os.environ.get("ACQ_FOLLOWUP_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
    try:
        day2_wait = max(1, min(30, int(os.environ.get("ACQ_FOLLOWUP_DAY2", "4") or "4")))
    except ValueError:
        day2_wait = 4
    try:
        day3_total = max(day2_wait + 1, min(60, int(os.environ.get("ACQ_FOLLOWUP_DAY3", "10") or "10")))
    except ValueError:
        day3_total = max(day2_wait + 1, 10)
    max_steps = 3 if fup_enabled else 1
    due = acq_store.deals_due_for_pursuit(
        conn, limit=remaining, max_steps=max_steps, zero_down_only=zero_down_only, skip_overpriced=skip_overpriced
    )
    sent = 0
    errors: list[str] = []
    for deal in due:
        step = int(deal.get("step_sent") or 0) + 1
        to_addr = str(deal.get("broker_email") or "").strip()
        if not to_addr:
            continue
        subject, body = compose_inquiry(deal, step=step)
        if dry_run:
            sent += 1
            continue
        try:
            in_reply_to = str(deal.get("last_message_id") or "").strip() or None
            result = mailer.send_email(
                to_addr,
                subject,
                body,
                dry_run=False,
                in_reply_to=in_reply_to,
            )
            if result.status != "sent":
                err = f"{deal.get('title')}: {result.error or result.status}"
                errors.append(err)
                log.warning("Acquisition send not delivered (%s)", err)
                continue
            acq_store.record_outbound(
                conn,
                int(deal["id"]),
                step=step,
                subject=subject,
                body=body,
                message_id=result.message_id or "",
                followup_days=day2_wait if step == 1 else max(1, day3_total - day2_wait),
            )
            sent += 1
            log.info("Sent acquisition inquiry step %d to %s for %r", step, to_addr, deal.get("title"))
        except Exception as exc:
            err = f"{deal.get('title')}: {exc}"
            errors.append(err)
            log.warning("Acquisition send failed (%s)", err)

    ended = datetime.now().isoformat(timespec="seconds")
    if sent or errors:
        acq_store.record_run(
            conn,
            kind="pursue",
            sent_count=sent,
            outcome="ok" if not errors else "partial",
            detail="; ".join(errors)[:350],
            started_at=started,
            ended_at=ended,
        )
    return {"sent": sent, "skipped_cap": False, "errors": errors}
