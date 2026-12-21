"""Compliance alerts, Michigan/Manistee deadline seeder, rental operations, PDFs & Command Autopilot."""

from __future__ import annotations

from datetime import date, datetime
import os
from pathlib import Path
import re
from typing import Any

import httpx

from acquisitions import documents as acq_docs
from command import scanners as cmd_scanners, store as cmd_store
from config import EXPORTS_DIR, OUTREACH_IDENTITY, SMTP
from core.logbook import get_logger
from sequencer import mailer

log = get_logger(__name__)


def _next_annual_date(month: int, day: int, *, today: date | None = None) -> str:
    t = today or date.today()
    cand = date(t.year, month, day)
    if cand < t:
        cand = date(t.year + 1, month, day)
    return cand.isoformat()


def seed_michigan_manistee_deadlines(conn, *, entity_name: str = "") -> dict[str, int]:
    """Seed core Michigan LLC, Manistee County property tax, rental ordinance & insurance deadlines."""
    ent = (entity_name or OUTREACH_IDENTITY.get("company") or "Tomey General Company LLC").strip()
    today = date.today()
    items = [
        {
            "item_key": f"mi-lara-annual:{ent.lower()}",
            "entity_name": ent,
            "category": "lara_llc",
            "title": "Michigan LARA LLC Annual Statement ($25 — keeps LLC in good standing)",
            "jurisdiction": "State of Michigan (LARA)",
            "due_date": _next_annual_date(2, 15, today=today),
            "recurrence": "annual",
            "estimated_cost": 25.0,
            "filing_url": "https://cofs.lara.state.mi.us/",
            "notes": "Due every February 15 for Michigan LLCs. Late/missed filings risk automatic dissolution.",
        },
        {
            "item_key": "manistee-tax-winter",
            "entity_name": ent,
            "category": "property_tax",
            "title": "Manistee County Winter Property Tax Payment Due (Dec 1 Bill)",
            "jurisdiction": "Manistee County Treasurer, MI",
            "due_date": _next_annual_date(2, 14, today=today),
            "recurrence": "annual",
            "estimated_cost": 0.0,
            "filing_url": "https://www.manisteecountymi.gov/",
            "notes": "Winter taxes are billed Dec 1 and due Feb 14 without penalty/interest.",
        },
        {
            "item_key": "manistee-tax-summer",
            "entity_name": ent,
            "category": "property_tax",
            "title": "Manistee County Summer Property Tax Payment Due (Jul 1 Bill)",
            "jurisdiction": "Manistee County Treasurer, MI",
            "due_date": _next_annual_date(9, 14, today=today),
            "recurrence": "annual",
            "estimated_cost": 0.0,
            "filing_url": "https://www.manisteecountymi.gov/",
            "notes": "Summer taxes are billed July 1 and due September 14 without penalty/interest.",
        },
        {
            "item_key": "manistee-rental-code",
            "entity_name": ent,
            "category": "rental_ordinance",
            "title": "City of Manistee / Local Rental Registration & Code Inspection Check",
            "jurisdiction": "City of Manistee / Manistee County, MI",
            "due_date": _next_annual_date(4, 1, today=today),
            "recurrence": "annual",
            "estimated_cost": 75.0,
            "filing_url": "https://www.manisteemi.gov/",
            "notes": "Verify Michigan Housing Law + City of Manistee rental registration, smoke/CO detectors & inspection cycle.",
        },
        {
            "item_key": f"insurance-annual-review:{ent.lower()}",
            "entity_name": ent,
            "category": "insurance",
            "title": "Annual General Liability & Landlord Policy Renewal Review",
            "jurisdiction": "Michigan",
            "due_date": _next_annual_date(3, 1, today=today),
            "recurrence": "annual",
            "estimated_cost": 0.0,
            "filing_url": "",
            "notes": "Shop renewal quotes 30–60 days before expiration and confirm each Property LLC is named insured.",
        },
    ]
    added = 0
    for it in items:
        _, is_new = cmd_store.upsert_compliance(conn, it)
        added += int(is_new)

    # Also sync active Seller Notes from Acquisitions Treasury if table exists
    try:
        rows = conn.execute(
            "SELECT id, deal_title, lender_name, monthly_payment, due_day FROM acq_seller_notes WHERE status='active'"
        ).fetchall()
        for r in rows:
            due_day = max(1, min(28, int(r["due_day"] or 1)))
            nxt = date(today.year, today.month, due_day)
            if nxt < today:
                m = today.month + 1
                y = today.year + (1 if m > 12 else 0)
                m = 1 if m > 12 else m
                nxt = date(y, m, due_day)
            _, is_new = cmd_store.upsert_compliance(
                conn,
                {
                    "item_key": f"seller-note:{int(r['id'])}",
                    "entity_name": ent,
                    "category": "seller_note",
                    "title": f"Seller Note / Land Contract Payment — {r['deal_title']}",
                    "jurisdiction": f"Payee: {r['lender_name'] or 'Seller'}",
                    "due_date": nxt.isoformat(),
                    "recurrence": "monthly",
                    "estimated_cost": float(r["monthly_payment"] or 0.0),
                    "notes": "Synced from Acquisitions Seller-Note Treasury.",
                },
            )
            added += int(is_new)
    except Exception:
        pass
    return {"total": len(items), "added": added}


def _alert_email() -> str:
    return (
        os.environ.get("CMD_ALERT_EMAIL", "").strip()
        or os.environ.get("ACQ_ALERT_EMAIL", "").strip()
        or os.environ.get("ABD_OWNER_REPORT_TO", "").strip()
        or os.environ.get("SMTP_EMAIL", "").strip()
        or str(SMTP.get("email") or "").strip()
    )


def _push_url() -> str:
    return (os.environ.get("CMD_PUSH_URL", "").strip() or os.environ.get("ACQ_PUSH_URL", "").strip())


def check_compliance_alerts(conn) -> dict[str, Any]:
    """Fire 60/30/7/0-day reminders once per window for upcoming compliance & tax deadlines."""
    items = cmd_store.list_compliance(conn, include_done=False)
    due_alerts: list[tuple[dict[str, Any], int]] = []
    for it in items:
        dl = int(it.get("days_left") or 999)
        last_w = int(it.get("last_alert_window") or 999)
        target_w = None
        for w in (0, 7, 30, 60):
            if dl <= w:
                target_w = w
                break
        if target_w is not None and target_w < last_w:
            due_alerts.append((it, target_w))

    if not due_alerts:
        return {"alerted": 0, "sent": False}

    lines = ["Upcoming Compliance, Tax & Rental-Ordinance Deadlines:\n"]
    for it, w in due_alerts:
        dl = int(it["days_left"])
        tag = "OVERDUE" if dl < 0 else (f"DUE TODAY" if dl == 0 else f"IN {dl} DAYS")
        lines.append(
            f"- [{tag}] {it['title']} ({it['entity_name']}) — Due {it['due_date']}"
            + (f" · Est. ${float(it['estimated_cost']):,.2f}" if float(it.get("estimated_cost") or 0) > 0 else "")
            + (f" · {it['filing_url']}" if it.get("filing_url") else "")
        )
    body = "\n".join(lines)
    sent = False
    to_addr = _alert_email()
    if to_addr and SMTP.get("email") and SMTP.get("password"):
        res = mailer.send_email(to_addr, f"El Grande Compliance Alert ({len(due_alerts)} deadline(s))", body, dry_run=False)
        sent = res.status == "sent"
    purl = _push_url()
    if purl:
        try:
            httpx.post(purl, content=body.encode("utf-8"), headers={"Title": "El Grande Compliance Alert"}, timeout=8.0)
            sent = True
        except Exception as exc:
            log.debug("Compliance push skipped: %s", exc)

    now = datetime.now().isoformat(timespec="seconds")
    for it, w in due_alerts:
        conn.execute(
            "UPDATE cmd_compliance SET last_alert_window=?, updated_at=? WHERE id=?",
            (int(w), now, int(it["id"])),
        )
    conn.commit()
    return {"alerted": len(due_alerts), "sent": sent}


def send_due_rent_reminders(conn, *, period_ym: str | None = None) -> dict[str, Any]:
    """Send polite rent-due reminders ONLY for In-House managed units (never West Shore PM managed units)."""
    ym = period_ym or date.today().strftime("%Y-%m")
    cmd_store.ensure_monthly_rent_ledger(conn, ym)
    rows = conn.execute(
        """SELECT l.id, l.amount_due, l.amount_paid, l.reminder_sent_at,
                  u.unit_label, u.tenant_name, u.tenant_email, u.rent_due_day,
                  p.name AS property_name, p.entity_name, p.management_mode
           FROM cmd_rent_ledger l
           JOIN cmd_units u ON u.id = l.unit_id
           JOIN cmd_properties p ON p.id = u.property_id
           WHERE l.period_ym = ? AND l.status != 'paid' AND p.management_mode = 'in_house'
             AND u.tenant_email != '' AND l.reminder_sent_at = ''""",
        (ym,),
    ).fetchall()
    sent_count = 0
    now = datetime.now().isoformat(timespec="seconds")
    for r in rows:
        bal = max(0.0, float(r["amount_due"]) - float(r["amount_paid"]))
        if bal <= 0:
            continue
        subj = f"Rent Reminder ({ym}) — {r['property_name']} {r['unit_label']}"
        body = (
            f"Hi {r['tenant_name'] or 'Resident'},\n\n"
            f"Friendly reminder that your {ym} rent balance of ${bal:,.2f} for {r['property_name']} ({r['unit_label']}) "
            f"is due on day {int(r['rent_due_day'] or 1)} of the month.\n\n"
            f"If you have already submitted payment, please disregard this note. Reply anytime if you need maintenance or assistance.\n\n"
            f"Thank you,\n{r['entity_name'] or 'Tomey General Company LLC'}"
        )
        if SMTP.get("email") and SMTP.get("password"):
            res = mailer.send_email(str(r["tenant_email"]), subj, body, dry_run=False)
            if res.status == "sent":
                conn.execute("UPDATE cmd_rent_ledger SET reminder_sent_at=? WHERE id=?", (now, int(r["id"])))
                sent_count += 1
    conn.commit()
    return {"eligible": len(rows), "sent": sent_count}


def push_maintenance_to_job_desk(conn, ticket_id: int) -> tuple[bool, str]:
    """Forward a rental maintenance ticket directly into El Grande's Job Desk Work Orders if available."""
    row = conn.execute(
        """SELECT m.*, p.name AS property_name, p.address
           FROM cmd_maintenance m JOIN cmd_properties p ON p.id = m.property_id
           WHERE m.id=?""",
        (int(ticket_id),),
    ).fetchone()
    if not row:
        return False, "Maintenance ticket not found."
    ref = f"RENT-WO-{int(ticket_id)}"
    try:
        import work_orders as desk_wo  # type: ignore
        if hasattr(desk_wo, "create_work_order"):
            wo = desk_wo.create_work_order(
                customer_name=f"{row['property_name']} (Internal Rental)",
                service_address=str(row["address"] or ""),
                summary=f"[Rental Maintenance] {row['title']}",
                notes=str(row["notes"] or ""),
            )
            if isinstance(wo, dict) and wo.get("id"):
                ref = f"WO-{wo['id']}"
    except Exception as exc:
        log.debug("Direct Job Desk work_orders bridge fallback: %s", exc)
    conn.execute(
        "UPDATE cmd_maintenance SET desk_work_order_ref=?, status='in_progress', updated_at=? WHERE id=?",
        (ref, datetime.now().isoformat(timespec="seconds"), int(ticket_id)),
    )
    conn.commit()
    return True, f"Linked maintenance ticket to Job Desk ({ref})."


# =====================================================================
# PDF GENERATORS (BID CAPABILITY COVER + DISTRESSED OWNER LETTER)
# =====================================================================

def generate_bid_cover_pdf(bid: dict[str, Any], *, save_copy: bool = True) -> tuple[bytes, str, Path | None]:
    """Generate a ready-to-attach Public Bid / Municipal RFP Capability Statement & Cover Sheet PDF."""
    buyer = acq_docs._buyer_identity()
    today = datetime.now().strftime("%B %d, %Y")
    title = str(bid.get("title") or "Municipal / Public Solicitation").strip()
    agency = str(bid.get("agency") or "Issuing Agency").strip()
    sections = [
        ("1. SOLICITATION & BIDDER SUMMARY", [
            f"Date: {today}",
            f"Solicitation / RFP: {title}",
            f"Issuing Agency & Jurisdiction: {agency} ({bid.get('jurisdiction') or 'Michigan'})",
            f"Reference URL: {bid.get('url') or 'Direct Municipal Notice'}",
            f"Submission Deadline: {bid.get('due_date') or 'Verify on official bid notice'}",
            f"Submitting Vendor: {buyer['company']} — Principal: {buyer['name']} ({buyer['title']})",
            f"Contact: {buyer['phone'] or 'On file'} | {buyer['email'] or '—'} | {buyer['website'] or '—'}",
        ]),
        ("2. COMPANY CAPABILITIES & LOCAL EXECUTION", [
            f"{buyer['company']} is a Michigan-based general operating and contracting company rooted in Manistee County / Northern Michigan.",
            "Core Capabilities: Property maintenance, grounds & seasonal upkeep, hauling, repair & general contracting, equipment/supply sourcing, and turnkey project execution.",
            "Local Advantage: Direct owner accountability, rapid on-site mobilization in Manistee & surrounding Northern Michigan counties, and clean commercial invoicing.",
        ]),
        ("3. PRE-SUBMISSION COMPLIANCE CHECKLIST", [
            "[ ] Confirm mandatory site walkthrough / pre-bid conference date (if required).",
            "[ ] Attach current Certificate of Insurance (COI) naming issuing municipality as Additional Insured.",
            "[ ] Attach signed W-9, non-collusion affidavit, and itemized bid pricing sheet.",
            "[ ] Confirm Michigan LARA Good Standing & SAM.gov UEI (for federal solicitations).",
        ]),
    ]
    pdf_bytes = acq_docs._render_pdf_bytes(
        "PUBLIC BID COVER & CAPABILITY STATEMENT",
        f"{buyer['company']}  |  Michigan General Contracting & Operations",
        sections,
        f"Prepared by {buyer['company']} — El Grande Command Suite",
    )
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:38] or "bid"
    filename = f"Bid-Cover-{bid.get('id', 'draft')}-{slug}.pdf"
    saved: Path | None = None
    if save_copy:
        out_dir = EXPORTS_DIR / "command"
        out_dir.mkdir(parents=True, exist_ok=True)
        saved = out_dir / filename
        saved.write_bytes(pdf_bytes)
    return pdf_bytes, filename, saved


def generate_distressed_letter_pdf(prop: dict[str, Any], *, save_copy: bool = True) -> tuple[bytes, str, Path | None]:
    """Generate a respectful Direct-to-Owner Michigan Land Contract / Off-Market Purchase Letter PDF."""
    buyer = acq_docs._buyer_identity()
    today = datetime.now().strftime("%B %d, %Y")
    addr = str(prop.get("address") or "Your Property").strip()
    county = str(prop.get("county") or "Manistee County").strip()
    owner = str(prop.get("owner_name") or "Property Owner").strip()
    sections = [
        ("DIRECT LOCAL BUYER LETTER — NO BROKER COMMISSIONS", [
            f"Date: {today}",
            f"To: {owner}",
            f"Regarding Property: {addr} ({county}, {prop.get('state') or 'MI'})",
        ]),
        ("WHY I AM REACHING OUT", [
            f"Hello {owner},",
            f"My name is {buyer['name']} with {buyer['company']}, a local buyer here in {county} / Michigan. I am reaching out directly—not as a real estate agent—regarding your property at {addr}.",
            "If keeping up with taxes, repairs, tenants, or estate paperwork has become more trouble than it is worth, we can buy the property directly as-is with zero realtor commissions, zero repairs required, and a clean closing through a licensed Michigan title company.",
            "We can structure either a fast cash payoff of back taxes/liens or a Michigan Land Contract / seller-financed purchase that protects your equity and pays you steady monthly income.",
        ]),
        ("NO PRESSURE — DIRECT CONTACT", [
            f"If you would like a straightforward, confidential conversation with zero obligation, call or text me directly at {buyer['phone'] or '(add phone in Settings)'} or email {buyer['email'] or '(add email in Settings)'}.",
            f"Respectfully,\n{buyer['name']}, {buyer['title']} — {buyer['company']}",
        ]),
    ]
    pdf_bytes = acq_docs._render_pdf_bytes(
        "DIRECT PROPERTY PURCHASE INQUIRY",
        f"{buyer['company']}  |  Local {county}, Michigan Buyer",
        sections,
        f"{buyer['company']} — Direct Owner Outreach Letter",
    )
    slug = re.sub(r"[^a-z0-9]+", "-", addr.lower()).strip("-")[:38] or "property"
    filename = f"Owner-Letter-{prop.get('id', 'draft')}-{slug}.pdf"
    saved: Path | None = None
    if save_copy:
        out_dir = EXPORTS_DIR / "command"
        out_dir.mkdir(parents=True, exist_ok=True)
        saved = out_dir / filename
        saved.write_bytes(pdf_bytes)
    return pdf_bytes, filename, saved


# =====================================================================
# 24/7 COMMAND AUTOPILOT TICK
# =====================================================================

def _hours_since_last_run(conn, kind: str) -> float:
    row = conn.execute("SELECT ended_at FROM cmd_runs WHERE kind=? ORDER BY id DESC LIMIT 1", (kind,)).fetchone()
    if not row or not row["ended_at"]:
        return 9999.0
    try:
        dt = datetime.fromisoformat(str(row["ended_at"]))
        return max(0.0, (datetime.now() - dt).total_seconds() / 3600.0)
    except ValueError:
        return 9999.0


def run_command_tick(*, force: bool = False) -> dict[str, Any]:
    """Run all scheduled Command Suite background passes safely & idempotently."""
    conn = cmd_store.connect()
    try:
        try:
            scan_hours = max(1.0, float(os.environ.get("CMD_SCAN_INTERVAL_HOURS", "12") or "12"))
        except ValueError:
            scan_hours = 12.0

        summary: dict[str, Any] = {
            "compliance_alerts": check_compliance_alerts(conn),
            "rent_reminders": {"eligible": 0, "sent": 0},
            "bids": {"skipped": True},
            "distressed": {"skipped": True},
            "surplus": {"skipped": True},
            "grants": {"skipped": True},
        }
        # Auto rent-due reminders during days 1..5 of the month (for in_house properties only)
        if force or (1 <= date.today().day <= 5):
            summary["rent_reminders"] = send_due_rent_reminders(conn)

        if force or _hours_since_last_run(conn, "bids") >= scan_hours:
            summary["bids"] = cmd_scanners.scan_public_bids(conn)
        if force or _hours_since_last_run(conn, "distressed") >= scan_hours:
            summary["distressed"] = cmd_scanners.scan_distressed_properties(conn)
        if force or _hours_since_last_run(conn, "surplus") >= scan_hours:
            summary["surplus"] = cmd_scanners.scan_surplus_auctions(conn)
        if force or _hours_since_last_run(conn, "grants") >= 168.0:
            summary["grants"] = cmd_scanners.scan_grants(conn)
        return summary
    finally:
        conn.close()
