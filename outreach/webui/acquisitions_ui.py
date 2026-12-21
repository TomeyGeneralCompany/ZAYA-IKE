"""24/7 Zero-Down Acquisitions, Off-Market Retiring Owners, Diligence Auditor, Seller-Note Treasury & Guardrails UI."""

from __future__ import annotations

from datetime import datetime
import html
import os
import re
import subprocess
import threading
from typing import Any

from flask import Blueprint, Response, jsonify, request

from acquisitions import autopilot as acq_autopilot
from acquisitions import browser_scraper as acq_browser
from acquisitions import diligence as acq_diligence
from acquisitions import documents as acq_docs
from acquisitions import multichannel as acq_multi
from acquisitions import notifier as acq_notifier
from acquisitions import chambers as acq_chambers, offmarket as acq_offmarket
from acquisitions import pursuer as acq_pursuer
from acquisitions import scanner as acq_scanner
from acquisitions import store as acq_store
from acquisitions import treasury as acq_treasury
from acquisitions import underwriter as acq_uw
from config import SMTP
from webui.theme import EL_GRANDE_CSS, shell_close, shell_open

bp = Blueprint("acquisitions", __name__)

_bg_lock = threading.Lock()
_bg_state: dict[str, Any] = {"running": False, "task": "", "last_message": ""}


def _load_saved_settings() -> dict[str, str]:
    try:
        import office_settings
        return office_settings.existing()
    except Exception:
        return {}


def _save_desk_settings(updates: dict[str, str]) -> None:
    try:
        import office_settings
        office_settings.save(updates)
    except ImportError:
        pass
    for k, v in updates.items():
        os.environ[k] = v


def _cfg(key: str, default: str = "") -> str:
    saved = _load_saved_settings()
    if key in saved and str(saved.get(key) or "").strip() != "":
        return str(saved[key]).strip()
    return str(os.environ.get(key, default) or default).strip()


def _sanitize_env_line(raw: str, *, sep: str = "; ") -> str:
    items = [p.strip() for p in re.split(r"[\r\n;]+", str(raw or "")) if p.strip()]
    cleaned = sep.join(items)
    for bad in ("\r", "\n", "'", '"', "\\", "%"):
        cleaned = cleaned.replace(bad, "")
    return cleaned[:780]


def _ensure_linux_timer_enabled() -> None:
    try:
        subprocess.run(
            ["systemctl", "--user", "enable", "--now", "el-grande-outreach-send.timer"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _stage_badge(stage: str) -> tuple[str, str]:
    table = {
        "interested": ("YES — READY FOR PAPERWORK", "#0c7c59"),
        "under_contract": ("UNDER CONTRACT", "#1565c0"),
        "info_requested": ("INFO / NDA REQUESTED", "#b45309"),
        "pursuing": ("PURSUING", "#007a76"),
        "queued": ("QUEUED", "#1f2937"),
        "declined": ("DECLINED (NO)", "#c9031e"),
        "opt_out": ("OPTED OUT", "#6b7280"),
    }
    return table.get(stage, (stage.upper(), "#1f2937"))


def _verdict_badge(verdict: str, dscr: float) -> str:
    if verdict == "CASH_FLOW_POSITIVE":
        return f'<span style="display:inline-block;padding:2px 7px;border-radius:5px;font-size:11px;font-weight:800;background:#0c7c59;color:#fff">CASH-FLOW+ ({dscr:.2f}x DSCR)</span>'
    if verdict == "MARGINAL":
        return f'<span style="display:inline-block;padding:2px 7px;border-radius:5px;font-size:11px;font-weight:800;background:#b45309;color:#fff">MARGINAL ({dscr:.2f}x DSCR)</span>'
    if verdict == "OVERPRICED":
        return f'<span style="display:inline-block;padding:2px 7px;border-radius:5px;font-size:11px;font-weight:800;background:#c9031e;color:#fff">OVERPRICED ({dscr:.2f}x DSCR)</span>'
    return '<span style="display:inline-block;padding:2px 7px;border-radius:5px;font-size:11px;background:rgba(0,0,0,.35);color:#fff">Needs Financials</span>'


def _render_acquisitions_page(stage_filter: str = "", filter_mode: str = "") -> str:
    conn = acq_store.connect()
    try:
        stats = acq_store.summary_stats(conn)
        subs = acq_store.list_subsidiaries(conn)
        sub_sum = acq_store.subsidiary_summary(conn)
        notes = acq_store.list_seller_notes(conn)
        tsum = acq_treasury.treasury_summary(conn)
        guardrails = acq_treasury.evaluate_guardrails(conn)
        deals = acq_store.list_deals(
            conn,
            stage=stage_filter or None,
            zero_down_only=(filter_mode == "zero_down"),
            cash_flow_positive_only=(filter_mode == "cashflow"),
            limit=250,
        )
        if filter_mode == "offmarket":
            deals = [d for d in deals if str(d.get("platform") or "") == "off-market-direct"]
        runs = acq_store.recent_runs(conn, limit=12)
    finally:
        conn.close()

    enabled = _cfg("ACQ_AUTOPILOT_ENABLED", "0") == "1"
    regions = _cfg("ACQ_REGIONS", "Michigan, Midwest")
    asset_focus = _cfg("ACQ_ASSET_FOCUS", "both")
    zero_down_only = _cfg("ACQ_ZERO_DOWN_ONLY", "0") == "1"
    skip_overpriced = _cfg("ACQ_SKIP_OVERPRICED", "0") == "1"
    note_rate = _cfg("ACQ_NOTE_RATE_PCT", "7.0")
    note_years = _cfg("ACQ_NOTE_YEARS", "10")
    pm_partner = _cfg("ACQ_PM_PARTNER", "West Shore Property Management")
    pm_fee_pct = _cfg("ACQ_PM_FEE_PCT", "10.0")
    re_opex_pct = _cfg("ACQ_RE_OPEX_PCT", "30.0")
    browser_enabled = _cfg("ACQ_BROWSER_SCRAPE_ENABLED", "0") == "1"
    sms_enabled = _cfg("ACQ_SMS_ENABLED", "0") == "1"
    form_enabled = _cfg("ACQ_FORM_SUBMIT_ENABLED", "0") == "1"
    auto_screen = _cfg("ACQ_AUTO_SCREEN_REPLY", "0") == "1"
    digest_enabled = _cfg("ACQ_DIGEST_ENABLED", "1") != "0"
    digest_hour = _cfg("ACQ_DIGEST_HOUR", "8")
    offmarket_enabled = _cfg("ACQ_OFFMARKET_ENABLED", "0") == "1"
    offmarket_niches = _cfg("ACQ_OFFMARKET_NICHES", ", ".join(acq_offmarket.DEFAULT_OFFMARKET_NICHES))
    chamber_enabled = _cfg("ACQ_CHAMBER_ENABLED", "1") != "0"
    chamber_urls = _cfg("ACQ_CHAMBER_URLS", "").replace("; ", "\n")
    followup_enabled = _cfg("ACQ_FOLLOWUP_ENABLED", "1") != "0"
    followup_day2 = _cfg("ACQ_FOLLOWUP_DAY2", "4")
    followup_day3 = _cfg("ACQ_FOLLOWUP_DAY3", "10")
    guardrails_enabled = _cfg("ACQ_GUARDRAILS_ENABLED", "1") != "0"
    max_price = _cfg("ACQ_MAX_PRICE", "")
    daily_cap = _cfg("ACQ_DAILY_SEND_CAP", "15")
    scan_hours = _cfg("ACQ_SCAN_INTERVAL_HOURS", "6")
    brokerage_urls = _cfg("ACQ_BROKERAGE_URLS", "").replace("; ", "\n")
    custom_queries = _cfg("ACQ_CUSTOM_QUERIES", "").replace("; ", "\n")
    alert_email = _cfg("ACQ_ALERT_EMAIL", "") or _cfg("ABD_OWNER_REPORT_TO", "") or _cfg("SMTP_EMAIL", "") or SMTP.get("email", "")
    push_url = _cfg("ACQ_PUSH_URL", "")
    offer_template = acq_pursuer.load_template()
    smtp_ready = bool((_cfg("SMTP_EMAIL", "") or SMTP.get("email", "")) and (_cfg("SMTP_APP_PASSWORD", "") or SMTP.get("password", "")))
    browser_ok = acq_browser.browser_available()

    badge_bg = "#0c7c59" if enabled else "#c9031e"
    badge_txt = "24/7 AUTOPILOT RUNNING" if enabled else "PAUSED"
    smtp_note = (
        "Connected email & IMAP inbox active — scanning brokerages + off-market owners, underwriting 0%-down cash flow, pursuing via email/SMS/forms, guarding cash reserves, and alerting you on YES/NO."
        if smtp_ready
        else "Save your Gmail/SMTP email & App Password in Settings first so El Grande can send seller-financing inquiries and watch your inbox for YES/NO replies."
    )

    # Management-by-Exception Guardrail Strip
    if not guardrails:
        guardrail_html = (
            '<div style="padding:10px 14px;border-radius:8px;background:#0c7c59;border:1px solid rgba(255,255,255,.65);margin-bottom:14px;font-weight:700">'
            '✓ ABSENTEE-OWNER GUARDRAILS: ALL CLEAR — No reserve, margin, seller-note, or balloon red lines tripped.'
            '</div>'
        )
    else:
        g_items = ""
        for g in guardrails:
            g_bg = "#c9031e" if g["severity"] == "critical" else ("#b45309" if g["severity"] == "warning" else "#005f5c")
            g_items += (
                f'<div style="padding:9px 12px;border-radius:7px;background:{g_bg};border:1px solid rgba(255,255,255,.55);margin-top:8px">'
                f'<strong>[{html.escape(g["severity"].upper())}] {html.escape(g["title"])}</strong>'
                f'<div style="font-size:12px;margin-top:3px">{html.escape(g["detail"])}</div></div>'
            )
        guardrail_html = (
            f'<section style="background:#000;border:2px solid #c9031e;margin-bottom:16px">'
            f'<h2 style="margin:0 0 6px;color:#fff">⚠ Management-by-Exception Guardrails ({len(guardrails)} Flagged)</h2>'
            f'{g_items}</section>'
        )

    tabs = [
        ("", "", f"All ({stats['total']})"),
        ("", "zero_down", f"★ Zero-Down Priority ({stats['zero_down']})"),
        ("", "offmarket", "Direct Off-Market"),
        ("", "cashflow", f"$ Cash-Flow+ ({stats['cash_flow_positive']})"),
        ("interested", "", f"Ready for Paperwork ({stats['interested']})"),
        ("info_requested", "", f"Info / NDA ({stats['info_requested']})"),
        ("under_contract", "", f"Under Contract ({stats['under_contract']})"),
        ("pursuing", "", f"Pursuing ({stats['pursuing']})"),
        ("queued", "", f"Queued ({stats['queued']})"),
        ("declined", "", f"Declined / No ({stats['declined']})"),
    ]
    filter_parts = []
    for st_key, fm_key, label in tabs:
        is_active = (filter_mode == fm_key and stage_filter == st_key)
        if fm_key:
            href = f"/acquisitions?filter={fm_key}"
        elif st_key:
            href = f"/acquisitions?stage={st_key}"
        else:
            href = "/acquisitions"
        extra = "background:#000;border:2px solid #fff;" if is_active else ("background:#000;border:1px solid #00c4bf;" if fm_key else "")
        filter_parts.append(f'<a class="btn secondary" style="padding:8px 12px;font-size:13px;{extra}" href="{href}">{html.escape(label)}</a>')
    filter_html = "".join(filter_parts)

    rows_html = ""
    for d in deals:
        stage = str(d.get("stage") or "queued")
        b_label, b_color = _stage_badge(stage)
        did = int(d["id"])
        title = html.escape(str(d.get("title") or "Untitled listing"))
        url = str(d.get("listing_url") or "").strip()
        platform = html.escape(str(d.get("platform") or "brokerage"))
        is_off = str(d.get("platform") or "") == "off-market-direct"
        asset_lbl = "Real Estate" if d.get("asset_type") == "real_estate" else "Business"
        price = html.escape(str(d.get("asking_price") or "—"))
        cf = html.escape(str(d.get("cash_flow") or ""))
        loc = html.escape(str(d.get("location") or ""))
        score = int(d.get("financing_score") or 0)
        signals = html.escape(str(d.get("financing_signals") or ""))
        b_email = str(d.get("broker_email") or "").strip()
        b_phone = str(d.get("broker_phone") or "").strip()
        step_sent = int(d.get("step_sent") or 0)
        reply_snip = html.escape(str(d.get("reply_snippet") or "")[:240])
        alerted = bool(d.get("alerted_at"))
        pmt = int(d.get("monthly_payment") or 0)
        mnet = int(d.get("monthly_net") or 0)
        dscr = float(d.get("dscr") or 0.0)
        verdict = str(d.get("underwrite_verdict") or "NEEDS_FINANCIALS")

        struct = acq_uw.analyze_structure(d, subs)
        pros_li = "".join(f"<li>{html.escape(x)}</li>" for x in (struct["fold_pros"] if struct["recommendation"] == "FOLD_INTO_SUBSIDIARY" else struct["standalone_pros"]))
        cons_li = "".join(f"<li>{html.escape(x)}</li>" for x in (struct["fold_cons"] if struct["recommendation"] == "FOLD_INTO_SUBSIDIARY" else struct["standalone_cons"]))
        struct_html = (
            f'<details style="margin-top:6px;font-size:12px">'
            f'<summary style="cursor:pointer;font-weight:700;color:#fff">Structure: {html.escape(struct["headline"])}</summary>'
            f'<div style="background:rgba(0,0,0,.45);padding:8px;border-radius:6px;margin-top:4px">'
            f'<strong>Pros:</strong><ul style="margin:3px 0 6px 16px;padding:0">{pros_li}</ul>'
            f'<strong>Trade-offs:</strong><ul style="margin:3px 0 0 16px;padding:0">{cons_li}</ul>'
            f'</div></details>'
        )

        title_link = (
            f'<a href="{html.escape(url)}" target="_blank" rel="noopener" style="color:#fff;font-weight:800;text-decoration:underline">{title}</a>'
            if url.startswith(("http://", "https://"))
            else f"<strong>{title}</strong>"
        )
        contact_bits = []
        if b_email:
            contact_bits.append(f'<a href="mailto:{html.escape(b_email)}" style="color:#fff">{html.escape(b_email)}</a>')
        if b_phone:
            contact_bits.append(f'<a href="tel:{html.escape(b_phone)}" style="color:#fff;font-weight:700">{html.escape(b_phone)}</a>')
        if d.get("contact_form_url"):
            contact_bits.append('<span style="font-size:11px;opacity:.9">Broker Form Detected</span>')
        contact_cell = "<br>".join(contact_bits) or '<span class="muted">No direct contact yet</span>'

        channels = []
        if step_sent:
            channels.append(f"Email {step_sent}/3")
        if d.get("sms_sent_at"):
            channels.append("SMS ✓")
        if d.get("form_submitted_at"):
            channels.append("Form ✓")
        if d.get("auto_replied_at"):
            channels.append("Auto-Bio ✓")
        chan_html = f'<div style="font-size:11px;opacity:.92;margin-top:4px">{" · ".join(channels)}</div>' if channels else ""

        reply_cell = (
            f'<div style="font-size:12px;background:rgba(0,0,0,.35);padding:6px 8px;border-radius:6px;margin-top:4px">{reply_snip}</div>'
            + ('<div style="font-size:11px;color:#d1fae5;margin-top:3px">✓ Owner alerted</div>' if alerted else "")
            if reply_snip
            else (chan_html or '<span class="muted">Waiting in queue</span>')
        )
        if reply_snip and chan_html:
            reply_cell += chan_html

        zd_badge = '<span style="display:inline-block;margin-left:6px;padding:3px 8px;border-radius:6px;font-size:11px;font-weight:900;background:#000000;color:#00c4bf;border:1px solid #00c4bf">★ ZERO-DOWN PRIORITY</span>' if d.get("zero_down") else ""
        off_badge = '<span style="display:inline-block;margin-left:6px;padding:3px 8px;border-radius:6px;font-size:11px;font-weight:800;background:#111;color:#fde68a;border:1px solid #fde68a">OFF-MARKET DIRECT</span>' if is_off else ""
        cf_html = f'<div style="font-size:12px">CF/NOI: {cf}</div>' if cf else ""
        pmt_html = f'<div style="font-size:12px">0%-Down Note: <strong>${pmt:,}/mo</strong></div>' if pmt else ""
        net_sign = "+" if mnet >= 0 else "-"
        net_html = f'<div style="font-size:12px">Est. Net: <strong>{net_sign}${abs(mnet):,}/mo</strong></div>' if (pmt and d.get("cash_flow_num")) else ""
        pm_html = ""
        pm_btn = ""
        if str(d.get("asset_type") or "") == "real_estate":
            pm_btn = f'<a class="btn" href="/acquisitions/deal/{did}/pm-brief.pdf" style="padding:5px 8px;font-size:11px;background:#000;border:1px solid #fde68a;color:#fde68a">PM Brief PDF</a>'
            rp = acq_uw.underwrite_real_estate_rental(d, monthly_payment=float(pmt), cash_flow_annual=d.get("cash_flow_num"))
            if rp["has_rent_data"] and pmt:
                msign = "+" if rp["managed_monthly_net"] >= 0 else "-"
                ssign = "+" if rp["self_managed_monthly_net"] >= 0 else "-"
                pm_html = (
                    f'<div style="font-size:11px;background:rgba(0,0,0,.38);padding:4px 6px;border-radius:5px;margin-top:4px;border:1px solid rgba(253,230,138,.45)">'
                    f'<strong>{html.escape(rp["pm_partner"])} ({rp["pm_fee_pct"]:.0f}%):</strong> {msign}${abs(rp["managed_monthly_net"]):,}/mo ({rp["managed_dscr"]:.2f}x)<br>'
                    f'<strong>Self-Managed Later:</strong> {ssign}${abs(rp["self_managed_monthly_net"]):,}/mo (+${rp["annual_pm_savings_inhouse"]:,}/yr)'
                    f'</div>'
                )
        sig_html = f'<div style="font-size:11px;opacity:.9;margin-top:3px">{signals}</div>' if signals else ""
        loc_html = f" · {loc}" if loc else ""
        row_highlight = "background:rgba(12,124,89,.32);" if stage == "interested" else (
            "background:rgba(21,101,192,.28);" if stage == "under_contract" else ""
        )
        rows_html += (
            f'<tr style="{row_highlight}">'
            f'<td><span style="display:inline-block;padding:3px 8px;border-radius:6px;font-size:11px;font-weight:800;background:{b_color};color:#fff;border:1px solid rgba(255,255,255,.5)">{html.escape(b_label)}</span>{zd_badge}{off_badge}'
            f'<div style="margin-top:6px">{title_link}</div>'
            f'<div style="font-size:12px;opacity:.9">{asset_lbl} · {platform}{loc_html}</div>'
            f'{struct_html}</td>'
            f'<td><strong>{price}</strong>{cf_html}{pmt_html}{net_html}{pm_html}'
            f'<div style="margin-top:5px">{_verdict_badge(verdict, dscr)}</div>'
            f'<div style="font-size:12px;margin-top:4px">Score: <strong>{score}/100</strong></div>'
            f'{sig_html}</td>'
            f'<td>{contact_cell}</td>'
            f'<td>{reply_cell}</td>'
            f'<td><div style="display:flex;flex-wrap:wrap;gap:5px">'
            f'<a class="btn" href="/acquisitions/deal/{did}/diligence" style="padding:5px 8px;font-size:11px;background:#000;border:1px solid #fff;color:#fff">Diligence</a>'
            f'<a class="btn" href="/acquisitions/deal/{did}/loi.pdf" style="padding:5px 8px;font-size:11px;background:#000;border:1px solid #00c4bf;color:#00c4bf">LOI PDF</a>{pm_btn}'
            f"<button type='button' onclick=\"setStage({did},'under_contract')\" style='padding:5px 8px;font-size:11px;background:#1565c0'>Contract</button>"
            f"<button type='button' onclick=\"setStage({did},'interested')\" style='padding:5px 8px;font-size:11px;background:#0c7c59'>YES</button>"
            f"<button type='button' onclick=\"setStage({did},'declined')\" style='padding:5px 8px;font-size:11px;background:#c9031e'>NO</button>"
            f"<button type='button' onclick=\"setStage({did},'queued')\" style='padding:5px 8px;font-size:11px;background:#007a76'>Queue</button>"
            f'</div></td>'
            f"</tr>"
        )

    if not rows_html:
        rows_html = '<tr><td colspan="5" class="muted">No seller-financing opportunities in this view yet. Click <strong>Scan Brokerages Now</strong>, <strong>Scan Off-Market Owners</strong>, or paste listing URLs below.</td></tr>'

    sub_options = '<option value="">Unassigned / Parent Holding Co.</option>' + "".join(
        f'<option value="{int(s["id"])}">{html.escape(s["name"])}</option>' for s in subs
    )

    sub_rows = ""
    for s in subs:
        sid = int(s["id"])
        net_s = int(s["monthly_net"])
        net_col = "#d1fae5" if net_s >= 0 else "#fecaca"
        sub_rows += (
            f"<tr>"
            f"<td><strong>{html.escape(s['name'])}</strong><div style='font-size:12px;opacity:.9'>{html.escape(s['industry'] or 'Operating Entity')} · {html.escape(s['status'].upper())}</div></td>"
            f"<td>${int(s['monthly_revenue']):,}/mo</td>"
            f"<td>${int(s['monthly_expenses']):,}/mo</td>"
            f"<td style='font-weight:800;color:{net_col}'>{'+' if net_s >= 0 else '-'}${abs(net_s):,}/mo ({s['margin_pct']:.1f}%)</td>"
            f"<td>${int(s['cash_reserve']):,}</td>"
            f"<td><strong>{int(s['autonomy_score'])}/10</strong><div style='font-size:11px'>{html.escape(s['manager_name'] or 'Owner-managed')}</div></td>"
            f"<td><button type='button' onclick='deleteSub({sid})' style='padding:4px 8px;font-size:11px;background:#c9031e'>Remove</button></td>"
            f"</tr>"
        )
    if not sub_rows:
        sub_rows = '<tr><td colspan="7" class="muted">No subsidiaries logged yet. Add your operating companies below to track combined holding cash flow &amp; absentee-owner guardrails.</td></tr>'

    note_rows = ""
    for n in notes:
        nid = int(n["id"])
        st_lbl = "PAID OFF" if n["status"] == "paid_off" else f"Due Day {int(n['due_day'])}"
        bal_note = f"Balloon: {html.escape(n['balloon_date'])}" if n.get("balloon_date") else "Fully amortizing"
        sub_lbl = html.escape(n.get("subsidiary_name") or "Holding Co.")
        pay_btn = f"<button type='button' onclick='payNote({nid})' style='padding:4px 8px;font-size:11px;background:#0c7c59'>Record Payment</button>" if n["status"] == "active" else ""
        note_rows += (
            f"<tr>"
            f"<td><strong>{html.escape(n['deal_title'])}</strong><div style='font-size:12px;opacity:.9'>Seller: {html.escape(n['lender_name'])} · {sub_lbl}</div></td>"
            f"<td><strong>${int(n['current_balance']):,}</strong><div style='font-size:11px'>Orig: ${int(n['original_principal']):,} @ {float(n['interest_rate_pct']):.2f}%</div></td>"
            f"<td><strong>${int(n['monthly_payment']):,}/mo</strong><div style='font-size:11px'>{st_lbl} · {bal_note}</div></td>"
            f"<td style='font-size:12px'>{html.escape(str(n.get('last_paid_at') or 'Not yet recorded')[:10])}</td>"
            f"<td><div style='display:flex;gap:5px'>{pay_btn}<button type='button' onclick='deleteNote({nid})' style='padding:4px 8px;font-size:11px;background:#c9031e'>Remove</button></div></td>"
            f"</tr>"
        )
    if not note_rows:
        note_rows = '<tr><td colspan="5" class="muted">No active seller-carry notes logged yet. When you close a zero-down deal, log its promissory note here so El Grande tracks payments, balance payoff, and True Free Cash Flow.</td></tr>'

    run_rows = ""
    for r in runs:
        run_rows += (
            f"<tr><td>{html.escape(str(r.get('started_at') or ''))}</td>"
            f"<td><strong>{html.escape(str(r.get('kind') or '').upper())}</strong></td>"
            f"<td>{int(r.get('new_count') or 0)} new / {int(r.get('sent_count') or 0)} sent / {int(r.get('replies_count') or 0)} replies / {int(r.get('alerts_count') or 0)} alerts</td>"
            f"<td>{html.escape(str(r.get('outcome') or ''))}{(' — ' + html.escape(str(r.get('detail') or '')[:120])) if r.get('detail') else ''}</td></tr>"
        )
    if not run_rows:
        run_rows = '<tr><td colspan="4" class="muted">No acquisition runs logged yet.</td></tr>'

    def _sel(cond: bool) -> str:
        return " selected" if cond else ""

    browser_status = "Playwright/Chromium detected" if browser_ok else "HTTPX mode (install playwright+chromium for JS walls)"
    fcf = int(tsum["true_free_cash_flow"])
    fcf_bg = "#0c7c59" if fcf >= 0 else "#c9031e"

    body = (
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>24/7 Zero-Down Acquisitions &amp; Holding Suite — El Grande</title>"
        f"<style>{EL_GRANDE_CSS}"
        f".acq-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px}}"
        f".acq-field{{display:flex;flex-direction:column;gap:5px}}"
        f".acq-field label{{font-size:12px;font-weight:800;letter-spacing:.04em;text-transform:uppercase}}"
        f".acq-field input,.acq-field select,.acq-field textarea{{width:100%}}"
        f".acq-actions{{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-top:12px}}"
        f".acq-table{{width:100%;border-collapse:collapse}}"
        f".acq-table th,.acq-table td{{padding:10px;border-bottom:1px solid rgba(255,255,255,.32);text-align:left;vertical-align:top;font-size:13px}}"
        f"</style></head><body>"
        + shell_open(
            "acquisitions",
            "24/7 Zero-Down Acquisitions & Holding Suite",
            "Brokerage + Off-Market Direct Owner Pipeline, Zero-Down DSCR Underwriting, 30-Day Diligence & Red-Flag Auditor, 1-Click LOI PDFs, Seller-Note Treasury & Absentee-Owner Guardrails.",
        )
        + guardrail_html
        + f"""
<section>
  <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px">
    <div>
      <h2 style="margin:0 0 6px">24/7 Acquisition Autopilot</h2>
      <span id="acq-badge" style="display:inline-block;padding:5px 12px;border-radius:8px;font-weight:800;font-size:12px;letter-spacing:.05em;background:{badge_bg};color:#fff;border:1px solid rgba(255,255,255,.7)">{badge_txt}</span>
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:10px">
      <button type="button" id="btn-acq-start" onclick="toggleAutopilot(true)" style="background:#0c7c59;border:2px solid #fff;font-weight:800">Start 24/7 Acquisitions</button>
      <button type="button" id="btn-acq-stop" onclick="toggleAutopilot(false)" style="background:#c9031e;border:2px solid #fff;font-weight:800">Pause Acquisitions</button>
    </div>
  </div>
  <p id="acq-status" class="hint" style="margin-top:10px">{html.escape(smtp_note)}</p>
  <div class="acq-actions">
    <button type="button" onclick="runAction('/api/acquisitions/preset/manistee-real-estate','Applying Manistee County Seller-Financed Real Estate + West Shore PM preset…')" style="background:#000;border:2px solid #00e5dc;color:#00e5dc;font-weight:900">Apply Manistee County Real Estate + West Shore PM Preset</button>
    <button type="button" onclick="runAction('/api/acquisitions/scan','Scanning business brokerages & real estate platforms…')">Scan Brokerages Now</button>
    <button type="button" onclick="runAction('/api/acquisitions/offmarket-scan','Finding unlisted retiring local owners directly…')" style="background:#000;border:1px solid #fde68a;color:#fde68a">Scan Off-Market Owners</button>
    <button type="button" onclick="runAction('/api/acquisitions/chambers/scan','Harvesting Northern Michigan Chambers of Commerce for 20+ yr retiring-owner businesses…')" style="background:#000;border:1px solid #00e5dc;color:#00e5dc">Scan Local Chambers (Retiring Owners)</button>
    <button type="button" class="secondary" onclick="runAction('/api/acquisitions/check-replies','Checking inbox for YES/NO replies, auto-bio screening & alerts…')">Check Replies &amp; Alert Me</button>
    <button type="button" class="secondary" onclick="runAction('/api/acquisitions/pursue','Sending prioritized zero-down & off-market emails…')">Send Queued Emails</button>
    <button type="button" class="secondary" onclick="runAction('/api/acquisitions/multichannel','Running Twilio SMS & broker contact-form outreach…')">Run SMS &amp; Forms</button>
    <button type="button" class="secondary" onclick="runAction('/api/acquisitions/digest','Sending Daily Executive Brief…')">Send Daily Brief Now</button>
    <a class="btn secondary" href="/acquisitions/buyer-profile.pdf" style="background:#000;border:1px solid #00c4bf;color:#00c4bf">Buyer Profile PDF</a>
  </div>
</section>

<div class="cards">
  <div class="card" style="background:#000000;border:2px solid #00c4bf"><strong>{stats['zero_down']}</strong>★ Zero-Down Priority</div>
  <div class="card" style="background:#0c7c59"><strong>{stats['interested']}</strong>Ready for Paperwork (YES)</div>
  <div class="card" style="background:#005f5c"><strong>{stats['cash_flow_positive']}</strong>Day-1 Cash-Flow+</div>
  <div class="card"><strong>{stats['pursuing']}</strong>Pursuing</div>
  <div class="card"><strong>{stats['sent_today']}</strong>Emails Today</div>
  <div class="card" style="background:{fcf_bg};border:1px solid #fff"><strong>{'+' if fcf >= 0 else '-'}${abs(fcf):,}/mo</strong>True Free Cash Flow</div>
</div>

<section>
  <h2>Opportunities, Zero-Down Underwriting, Diligence &amp; LOI Packets</h2>
  <div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px">{filter_html}</div>
  <div style="overflow-x:auto">
    <table class="acq-table">
      <thead><tr><th>Opportunity &amp; Structure Advisor</th><th>0%-Down Underwriting &amp; Score</th><th>Contact</th><th>Replies &amp; Channels</th><th>Actions</th></tr></thead>
      <tbody>{rows_html}</tbody>
    </table>
  </div>
</section>

<section>
  <h2>Holding-Company Seller-Note Ledger &amp; Cash-Sweep Treasury</h2>
  <p class="hint">Track every closed seller-financed note alongside your subsidiaries. El Grande calculates <strong>True Free Cash Flow After All Seller Notes</strong> and triggers absentee-owner red-line alerts 7 days before payments or 180 days before balloons.</p>
  <div class="cards" style="margin:10px 0 14px">
    <div class="card"><strong>${tsum['subsidiary_net_monthly']:,}/mo</strong>Subsidiaries Net</div>
    <div class="card" style="background:#b45309"><strong>-${tsum['monthly_notes_total']:,}/mo</strong>Active Seller Notes ({tsum['active_notes_count']})</div>
    <div class="card" style="background:{fcf_bg};border:2px solid #fff"><strong>{'+' if fcf >= 0 else '-'}${abs(fcf):,}/mo</strong>True Free Cash Flow</div>
    <div class="card"><strong>${tsum['total_note_balance']:,}</strong>Total Note Balance</div>
    <div class="card"><strong>{tsum['note_reserve_months']:.1f} mo</strong>Note Reserve Buffer</div>
  </div>
  <div style="overflow-x:auto;margin-bottom:14px">
    <table class="acq-table">
      <thead><tr><th>Acquired Asset / Seller</th><th>Balance &amp; Rate</th><th>Monthly Payment &amp; Due</th><th>Last Paid</th><th>Actions</th></tr></thead>
      <tbody>{note_rows}</tbody>
    </table>
  </div>
  <form id="note-form" onsubmit="saveNote(event)">
    <div class="acq-grid">
      <div class="acq-field"><label>Acquired Business / Property</label><input name="deal_title" required placeholder="Midwest Storage 42 Units"></div>
      <div class="acq-field"><label>Seller / Note Holder Name</label><input name="lender_name" required placeholder="John Smith"></div>
      <div class="acq-field"><label>Linked Subsidiary</label><select name="subsidiary_id">{sub_options}</select></div>
      <div class="acq-field"><label>Original Note Principal ($)</label><input name="original_principal" required placeholder="450000"></div>
      <div class="acq-field"><label>Interest Rate (%)</label><input name="interest_rate_pct" value="7.0"></div>
      <div class="acq-field"><label>Monthly Payment ($ — blank auto-calc)</label><input name="monthly_payment" placeholder="5225"></div>
      <div class="acq-field"><label>Due Day (1-28)</label><input name="due_day" type="number" min="1" max="28" value="1"></div>
      <div class="acq-field"><label>Balloon Date (YYYY-MM-DD, opt)</label><input name="balloon_date" placeholder="2031-06-01"></div>
    </div>
    <div class="acq-actions">
      <button type="submit">Add Active Seller Note</button>
      <span id="note-msg" class="hint"></span>
    </div>
  </form>
</section>

<section>
  <h2>Tomey General Company LLC — Subsidiaries &amp; Autonomy Scorecard</h2>
  <div class="cards" style="margin:10px 0 14px">
    <div class="card"><strong>{sub_sum['count']}</strong>Active Subsidiaries</div>
    <div class="card"><strong>${sub_sum['monthly_revenue']:,}</strong>Combined Revenue / mo</div>
    <div class="card" style="background:#0c7c59"><strong>${sub_sum['monthly_net']:,}</strong>Combined Net / mo</div>
    <div class="card"><strong>${sub_sum['cash_reserve']:,}</strong>Cash Reserves</div>
    <div class="card"><strong>{sub_sum['avg_autonomy']}/10</strong>Avg Autonomy</div>
  </div>
  <div style="overflow-x:auto;margin-bottom:14px">
    <table class="acq-table">
      <thead><tr><th>Subsidiary</th><th>Revenue</th><th>Expenses</th><th>Net Profit</th><th>Cash Reserve</th><th>Autonomy / Manager</th><th></th></tr></thead>
      <tbody>{sub_rows}</tbody>
    </table>
  </div>
  <form id="sub-form" onsubmit="saveSub(event)">
    <div class="acq-grid">
      <div class="acq-field"><label>Subsidiary Name</label><input name="name" required placeholder="All By DeVoll LLC"></div>
      <div class="acq-field"><label>Industry / Trade</label><input name="industry" placeholder="Mobile Mechanic, Publishing, Storage"></div>
      <div class="acq-field"><label>Monthly Revenue ($)</label><input name="monthly_revenue" placeholder="12000"></div>
      <div class="acq-field"><label>Monthly Expenses ($)</label><input name="monthly_expenses" placeholder="6500"></div>
      <div class="acq-field"><label>Cash Reserve ($)</label><input name="cash_reserve" placeholder="15000"></div>
      <div class="acq-field"><label>Manager / Operator</label><input name="manager_name" placeholder="GM Name or Owner"></div>
      <div class="acq-field"><label>Autonomy Score (1-10)</label><input name="autonomy_score" type="number" min="1" max="10" value="7"></div>
    </div>
    <div class="acq-actions">
      <button type="submit">Add / Update Subsidiary</button>
      <span id="sub-msg" class="hint"></span>
    </div>
  </form>
</section>

<section>
  <h2>Target Criteria, Off-Market, Underwriting, Multi-Channel &amp; Guardrail Settings</h2>
  <form id="acq-settings-form" onsubmit="saveSettings(event)">
    <div class="acq-grid">
      <div class="acq-field"><label>Target Regions / States</label><input name="regions" value="{html.escape(regions)}"></div>
      <div class="acq-field"><label>Asset Focus</label>
        <select name="asset_focus">
          <option value="both"{_sel(asset_focus == "both")}>Businesses + Real Estate</option>
          <option value="business"{_sel(asset_focus == "business")}>Businesses Only</option>
          <option value="real_estate"{_sel(asset_focus == "real_estate")}>Real Estate Only</option>
        </select>
      </div>
      <div class="acq-field"><label>Financing Priority Filter</label>
        <select name="zero_down_only">
          <option value="0"{_sel(not zero_down_only)}>Zero-Down Priority First, Then Seller Financing</option>
          <option value="1"{_sel(zero_down_only)}>Strict Zero-Down / 100% Seller Financing ONLY</option>
        </select>
      </div>
      <div class="acq-field"><label>Off-Market Retiring Owner Engine</label>
        <select name="offmarket_enabled">
          <option value="0"{_sel(not offmarket_enabled)}>Manual Scan Only</option>
          <option value="1"{_sel(offmarket_enabled)}>Auto-Hunt Off-Market Owners 24/7</option>
        </select>
      </div>
      <div class="acq-field"><label>Off-Market Target Niches</label><input name="offmarket_niches" value="{html.escape(offmarket_niches)}"></div>
      <div class="acq-field"><label>Local Chamber Retiring-Owner Harvester</label>
        <select name="chamber_enabled">
          <option value="1"{_sel(chamber_enabled)}>Enabled — Harvest Manistee, Ludington, Cadillac, Benzie &amp; Traverse Chambers</option>
          <option value="0"{_sel(not chamber_enabled)}>Disabled</option>
        </select>
      </div>
      <div class="acq-field"><label>Extra Chamber Directory URLs (Optional)</label><input name="chamber_urls" value="{html.escape(chamber_urls.replace(chr(10), '; '))}" placeholder="https://chamber.example/list/"></div>
      <div class="acq-field"><label>Governed 3-Touch Follow-Up Cadence</label>
        <select name="followup_enabled">
          <option value="1"{_sel(followup_enabled)}>Enabled — 3 Touches (Auto-Stops Immediately on Any Reply)</option>
          <option value="0"{_sel(not followup_enabled)}>Single Initial Touch Only</option>
        </select>
      </div>
      <div class="acq-field"><label>Follow-Up Touch #2 Wait (Days)</label><input name="followup_day2" type="number" min="1" max="30" value="{html.escape(followup_day2)}"></div>
      <div class="acq-field"><label>Final Touch #3 Total Day</label><input name="followup_day3" type="number" min="2" max="60" value="{html.escape(followup_day3)}"></div>
      <div class="acq-field"><label>Absentee-Owner Guardrail Alerts</label>
        <select name="guardrails_enabled">
          <option value="1"{_sel(guardrails_enabled)}>Enabled (Email/Push Only on Red Lines)</option>
          <option value="0"{_sel(not guardrails_enabled)}>Dashboard Only</option>
        </select>
      </div>
      <div class="acq-field"><label>Underwriting Trap Filter</label>
        <select name="skip_overpriced">
          <option value="0"{_sel(not skip_overpriced)}>Flag Overpriced Deals (Still Allow Pursuit)</option>
          <option value="1"{_sel(skip_overpriced)}>Auto-Skip Overpriced Deals (DSCR &lt; 1.0)</option>
        </select>
      </div>
      <div class="acq-field"><label>0%-Down Note / Land Contract Rate (%)</label><input name="note_rate" value="{html.escape(note_rate)}"></div>
      <div class="acq-field"><label>0%-Down Note / Land Contract Term (Years)</label><input name="note_years" type="number" min="1" max="30" value="{html.escape(note_years)}"></div>
      <div class="acq-field"><label>Real Estate Property Manager Partner</label><input name="pm_partner" value="{html.escape(pm_partner)}" placeholder="West Shore Property Management"></div>
      <div class="acq-field"><label>Property Management Fee (%)</label><input name="pm_fee_pct" value="{html.escape(pm_fee_pct)}" placeholder="10.0"></div>
      <div class="acq-field"><label>Rental OpEx Reserve (Tax/Ins/Vacancy %)</label><input name="re_opex_pct" value="{html.escape(re_opex_pct)}" placeholder="30.0"></div>
      <div class="acq-field"><label>Max Asking Price (USD)</label><input name="max_price" value="{html.escape(max_price)}"></div>
      <div class="acq-field"><label>Daily Email Cap</label><input name="daily_cap" type="number" min="1" max="100" value="{html.escape(daily_cap)}"></div>
      <div class="acq-field"><label>Auto-Scan Every (Hours)</label><input name="scan_hours" type="number" min="1" max="72" value="{html.escape(scan_hours)}"></div>
      <div class="acq-field"><label>Browser Scraper ({html.escape(browser_status)})</label>
        <select name="browser_scrape">
          <option value="0"{_sel(not browser_enabled)}>Fast HTTPX + Auto-Fallback</option>
          <option value="1"{_sel(browser_enabled)}>Prefer Headless Chromium / Playwright</option>
        </select>
      </div>
      <div class="acq-field"><label>Twilio SMS Follow-Ups</label>
        <select name="sms_enabled">
          <option value="0"{_sel(not sms_enabled)}>Off (Email Only)</option>
          <option value="1"{_sel(sms_enabled)}>Enabled (Uses Settings Twilio)</option>
        </select>
      </div>
      <div class="acq-field"><label>Auto Broker Contact Forms</label>
        <select name="form_submit">
          <option value="0"{_sel(not form_enabled)}>Off</option>
          <option value="1"{_sel(form_enabled)}>Enabled (Non-CAPTCHA Forms Only)</option>
        </select>
      </div>
      <div class="acq-field"><label>Auto-Answer Buyer-Bio Screening</label>
        <select name="auto_screen">
          <option value="0"{_sel(not auto_screen)}>Off (Alert Only)</option>
          <option value="1"{_sel(auto_screen)}>Enabled (Auto-Send Buyer Bio + Alert)</option>
        </select>
      </div>
      <div class="acq-field"><label>Daily Executive Owner Brief</label>
        <select name="digest_enabled">
          <option value="1"{_sel(digest_enabled)}>Enabled (Once Daily)</option>
          <option value="0"{_sel(not digest_enabled)}>Off</option>
        </select>
      </div>
      <div class="acq-field"><label>Daily Brief Hour (0-23 Local)</label><input name="digest_hour" type="number" min="0" max="23" value="{html.escape(digest_hour)}"></div>
      <div class="acq-field"><label>Instant YES/NO &amp; Brief Email</label><input name="alert_email" type="email" value="{html.escape(alert_email)}"></div>
      <div class="acq-field"><label>Optional Phone Push URL (ntfy.sh)</label><input name="push_url" value="{html.escape(push_url)}"></div>
    </div>
    <div class="acq-grid" style="margin-top:12px">
      <div class="acq-field"><label>Extra Brokerage / Listing Pages (1 URL per line)</label><textarea name="brokerage_urls" rows="3">{html.escape(brokerage_urls)}</textarea></div>
      <div class="acq-field"><label>Custom Search Queries (1 per line)</label><textarea name="custom_queries" rows="3">{html.escape(custom_queries)}</textarea></div>
    </div>
    <div class="acq-field" style="margin-top:12px">
      <label>Zero-Down / Seller-Financing Inquiry Email Template</label>
      <textarea name="offer_template" rows="7">{html.escape(offer_template)}</textarea>
    </div>
    <div class="acq-actions">
      <button type="submit">Save All Acquisition Settings &amp; Re-Underwrite Deals</button>
      <span id="acq-save-msg" class="hint"></span>
    </div>
  </form>
</section>

<section>
  <h2>Paste Listing URLs or CSV to Pursue Immediately</h2>
  <p class="hint">Paste BizBuySell, BizQuest, LoopNet, Crexi, or broker URLs (one per line) or CSV rows with <code>title,asking_price,cash_flow,broker_email,broker_phone,listing_url,location,terms</code>.</p>
  <textarea id="acq-import-text" rows="4" style="width:100%" placeholder="https://www.bizbuysell.com/Business-Opportunity/..."></textarea>
  <div class="acq-actions">
    <button type="button" onclick="importDeals()">Import, Underwrite &amp; Queue</button>
    <span id="acq-import-msg" class="hint"></span>
  </div>
</section>

<section>
  <h2>Recent 24/7 Autopilot Activity</h2>
  <div style="overflow-x:auto">
    <table class="acq-table">
      <thead><tr><th>Time</th><th>Pass</th><th>Summary</th><th>Result</th></tr></thead>
      <tbody>{run_rows}</tbody>
    </table>
  </div>
</section>

<script>
async function toggleAutopilot(enable) {{
  const st = document.getElementById('acq-status');
  const badge = document.getElementById('acq-badge');
  st.textContent = enable ? 'Enabling 24/7 Acquisition Autopilot…' : 'Pausing 24/7 Acquisition Autopilot…';
  try {{
    const r = await fetch('/api/acquisitions/autopilot', {{
      method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{enabled: !!enable}})
    }});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Could not update autopilot.');
    badge.textContent = d.enabled ? '24/7 AUTOPILOT RUNNING' : 'PAUSED';
    badge.style.background = d.enabled ? '#0c7c59' : '#c9031e';
    st.textContent = d.message || (d.enabled ? '24/7 Acquisitions running.' : '24/7 Acquisitions paused.');
  }} catch (e) {{ st.textContent = 'Error: ' + e.message; }}
}}
async function runAction(url, label) {{
  const st = document.getElementById('acq-status');
  st.textContent = label;
  try {{
    const r = await fetch(url, {{method: 'POST'}});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Action failed.');
    st.textContent = d.message || 'Done — refreshing…';
    setTimeout(() => location.reload(), 900);
  }} catch (e) {{ st.textContent = 'Error: ' + e.message; }}
}}
async function saveSettings(ev) {{
  ev.preventDefault();
  const msg = document.getElementById('acq-save-msg');
  msg.textContent = 'Saving settings & re-underwriting deals…';
  const payload = Object.fromEntries(new FormData(ev.target).entries());
  try {{
    const r = await fetch('/api/acquisitions/settings', {{
      method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify(payload)
    }});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Save failed.');
    msg.textContent = d.message || 'Saved!';
    setTimeout(() => location.reload(), 700);
  }} catch (e) {{ msg.textContent = 'Error: ' + e.message; }}
}}
async function saveSub(ev) {{
  ev.preventDefault();
  const msg = document.getElementById('sub-msg');
  const payload = Object.fromEntries(new FormData(ev.target).entries());
  const r = await fetch('/api/acquisitions/subsidiaries', {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify(payload)}});
  const d = await r.json();
  msg.textContent = r.ok ? 'Subsidiary saved!' : ('Error: ' + (d.error || 'failed'));
  if (r.ok) setTimeout(() => location.reload(), 500);
}}
async function deleteSub(id) {{
  if ((await fetch('/api/acquisitions/subsidiaries/' + id + '/delete', {{method: 'POST'}})).ok) location.reload();
}}
async function saveNote(ev) {{
  ev.preventDefault();
  const msg = document.getElementById('note-msg');
  const payload = Object.fromEntries(new FormData(ev.target).entries());
  const r = await fetch('/api/acquisitions/notes', {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify(payload)}});
  const d = await r.json();
  msg.textContent = r.ok ? 'Seller note saved!' : ('Error: ' + (d.error || 'failed'));
  if (r.ok) setTimeout(() => location.reload(), 500);
}}
async function payNote(id) {{
  const r = await fetch('/api/acquisitions/notes/' + id + '/pay', {{method: 'POST'}});
  if (r.ok) location.reload();
}}
async function deleteNote(id) {{
  if ((await fetch('/api/acquisitions/notes/' + id + '/delete', {{method: 'POST'}})).ok) location.reload();
}}
async function importDeals() {{
  const box = document.getElementById('acq-import-text');
  const msg = document.getElementById('acq-import-msg');
  if (!box.value.trim()) {{ msg.textContent = 'Paste at least one URL or CSV row first.'; return; }}
  msg.textContent = 'Inspecting, underwriting & queuing…';
  try {{
    const r = await fetch('/api/acquisitions/import', {{
      method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{text: box.value}})
    }});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Import failed.');
    msg.textContent = d.message || 'Imported!';
    box.value = '';
    setTimeout(() => location.reload(), 900);
  }} catch (e) {{ msg.textContent = 'Error: ' + e.message; }}
}}
async function setStage(dealId, stage) {{
  if ((await fetch('/api/acquisitions/deal/' + dealId + '/stage', {{
    method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{stage}})
  }})).ok) location.reload();
}}
</script>
"""
        + shell_close()
        + "</body></html>"
    )
    return body


def _render_diligence_page(deal_id: int) -> str | None:
    conn = acq_store.connect()
    try:
        deal = acq_store.get_deal(conn, deal_id)
        if not deal:
            return None
        items = acq_store.ensure_diligence_checklist(conn, deal_id)
        audit = acq_store.latest_audit(conn, deal_id)
    finally:
        conn.close()

    done_n = sum(1 for it in items if it["status"] == "done")
    rows = ""
    for it in items:
        key = html.escape(it["item_key"])
        st = it["status"]
        col = "#0c7c59" if st == "done" else ("#c9031e" if st == "flagged" else "#1f2937")
        rows += (
            f"<tr>"
            f"<td><span style='padding:3px 8px;border-radius:5px;font-size:11px;font-weight:800;background:{col};color:#fff'>{html.escape(st.upper())}</span></td>"
            f"<td><strong>{html.escape(it['label'])}</strong></td>"
            f"<td><div style='display:flex;gap:6px'>"
            f"<button type='button' onclick=\"setItem('{key}','done')\" style='padding:5px 9px;font-size:12px;background:#0c7c59'>Done</button>"
            f"<button type='button' onclick=\"setItem('{key}','flagged')\" style='padding:5px 9px;font-size:12px;background:#c9031e'>Flag</button>"
            f"<button type='button' onclick=\"setItem('{key}','open')\" style='padding:5px 9px;font-size:12px;background:#007a76'>Open</button>"
            f"</div></td></tr>"
        )

    audit_html = '<p class="muted">No financial document audited yet. Upload a P&amp;L, tax return summary, or rent roll (TXT/CSV/PDF) or paste financial notes below.</p>'
    if audit:
        v = audit["verdict"]
        vcol = "#0c7c59" if v == "PASS" else ("#b45309" if v == "CAUTION" else "#c9031e")
        rf_li = "".join(f"<li>{html.escape(x)}</li>" for x in audit.get("red_flags", [])) or "<li>None detected.</li>"
        pos_li = "".join(f"<li>{html.escape(x)}</li>" for x in audit.get("positives", [])) or "<li>—</li>"
        audit_html = (
            f'<div style="padding:12px;border-radius:8px;background:rgba(0,0,0,.45);border:2px solid {vcol}">'
            f'<span style="padding:4px 10px;border-radius:6px;background:{vcol};color:#fff;font-weight:900;font-size:12px">{html.escape(v)} · Risk Score {int(audit["risk_score"])}/100</span>'
            f'<span style="margin-left:10px;font-size:12px;opacity:.9">Source: {html.escape(audit.get("source_name") or "Pasted financials")} ({html.escape(str(audit.get("created_at") or ""))})</span>'
            f'<div style="margin-top:10px"><strong>Red Flags &amp; Watch-Outs:</strong><ul style="margin:4px 0 8px 18px">{rf_li}</ul></div>'
            f'<div><strong>Strengths:</strong><ul style="margin:4px 0 0 18px">{pos_li}</ul></div></div>'
        )

    return (
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Due Diligence &amp; Red-Flag Audit — {html.escape(deal['title'])}</title>"
        f"<style>{EL_GRANDE_CSS}.acq-table{{width:100%;border-collapse:collapse}}.acq-table th,.acq-table td{{padding:10px;border-bottom:1px solid rgba(255,255,255,.32);text-align:left;font-size:13px}}</style></head><body>"
        + shell_open(
            "acquisitions",
            f"Due Diligence Room: {deal['title']}",
            f"Asking: {html.escape(deal.get('asking_price') or 'N/A')} · 0%-Down DSCR: {float(deal.get('dscr') or 0):.2f}x · Checklist: {done_n}/{len(items)} Complete",
        )
        + f"""
<div style="display:flex;flex-wrap:wrap;gap:10px;margin-bottom:14px">
  <a class="btn secondary" href="/acquisitions">← Back to Acquisitions</a>
  <a class="btn" href="/acquisitions/deal/{deal_id}/loi.pdf" style="background:#000;border:1px solid #00c4bf;color:#00c4bf">Download LOI PDF</a>
  {'<a class="btn" href="/acquisitions/deal/' + str(deal_id) + '/pm-brief.pdf" style="background:#000;border:1px solid #fde68a;color:#fde68a">Download West Shore PM Lease-Up Brief PDF</a>' if str(deal.get('asset_type') or '') == 'real_estate' else ''}
</div>

<section>
  <h2>Financial Red-Flag Auditor (Drop P&amp;L, Rent Roll, or CIM Text)</h2>
  {audit_html}
  <form id="audit-form" onsubmit="runAudit(event)" style="margin-top:14px">
    <div style="margin-bottom:10px">
      <label style="display:block;font-weight:800;font-size:12px;margin-bottom:5px">UPLOAD FINANCIAL DOCUMENT (TXT, CSV, OR PDF)</label>
      <input type="file" id="audit-file" name="file" accept=".txt,.csv,.pdf">
    </div>
    <div style="margin-bottom:10px">
      <label style="display:block;font-weight:800;font-size:12px;margin-bottom:5px">OR PASTE P&amp;L / TAX SUMMARY / LEASE / BROKER NOTES</label>
      <textarea id="audit-text" name="text" rows="5" style="width:100%" placeholder="Paste 2024/2025 revenue, lease expiration, customer breakdown, liens, or owner hours…"></textarea>
    </div>
    <button type="submit">Run Red-Flag Financial Audit</button>
    <span id="audit-msg" class="hint" style="margin-left:10px"></span>
  </form>
</section>

<section>
  <h2>30-Day Pre-Closing Checklist ({done_n}/{len(items)} Done)</h2>
  <table class="acq-table">
    <thead><tr><th>Status</th><th>Checklist Item</th><th>Update</th></tr></thead>
    <tbody>{rows}</tbody>
  </table>
</section>

<script>
async function setItem(key, status) {{
  const r = await fetch('/api/acquisitions/deal/{deal_id}/diligence', {{
    method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{item_key: key, status}})
  }});
  if (r.ok) location.reload();
}}
async function runAudit(ev) {{
  ev.preventDefault();
  const msg = document.getElementById('audit-msg');
  msg.textContent = 'Auditing financials & checking for deal-breakers…';
  const fd = new FormData(ev.target);
  const r = await fetch('/api/acquisitions/deal/{deal_id}/audit', {{method: 'POST', body: fd}});
  const d = await r.json();
  if (!r.ok) {{ msg.textContent = 'Error: ' + (d.error || 'Audit failed'); return; }}
  msg.textContent = 'Audit complete: ' + d.audit.verdict + ' (Risk ' + d.audit.risk_score + '/100)';
  setTimeout(() => location.reload(), 600);
}}
</script>
"""
        + shell_close()
        + "</body></html>"
    )


@bp.route("/acquisitions")
def acquisitions_page():
    stage = (request.args.get("stage") or "").strip().lower()
    fmode = (request.args.get("filter") or "").strip().lower()
    return Response(_render_acquisitions_page(stage_filter=stage, filter_mode=fmode), mimetype="text/html")


@bp.route("/acquisitions/deal/<int:deal_id>/diligence")
def acquisitions_diligence_page(deal_id: int):
    rendered = _render_diligence_page(deal_id)
    if rendered is None:
        return jsonify({"ok": False, "error": "Deal not found"}), 404
    return Response(rendered, mimetype="text/html")


@bp.route("/api/acquisitions/deal/<int:deal_id>/diligence", methods=["GET", "POST"])
def acquisitions_deal_diligence_api(deal_id: int):
    conn = acq_store.connect()
    try:
        if request.method == "POST":
            data = request.get_json(silent=True) or {}
            acq_store.ensure_diligence_checklist(conn, deal_id)
            acq_store.set_diligence_item_status(
                conn, deal_id, str(data.get("item_key") or ""), str(data.get("status") or "open"), str(data.get("note") or "")
            )
        items = acq_store.ensure_diligence_checklist(conn, deal_id)
        return jsonify({"ok": True, "items": items})
    finally:
        conn.close()


@bp.route("/api/acquisitions/deal/<int:deal_id>/audit", methods=["POST"])
def acquisitions_deal_audit_api(deal_id: int):
    conn = acq_store.connect()
    try:
        deal = acq_store.get_deal(conn, deal_id)
        if not deal:
            return jsonify({"ok": False, "error": "Deal not found"}), 404
        raw_text = ""
        source_name = "Pasted notes"
        if request.content_type and "multipart/form-data" in request.content_type:
            raw_text = str(request.form.get("text") or "").strip()
            up = request.files.get("file")
            if up and up.filename:
                source_name = up.filename
                file_text = acq_diligence.extract_text_from_upload(up.filename, up.read())
                raw_text = (file_text + "\n" + raw_text).strip()
        else:
            data = request.get_json(silent=True) or {}
            raw_text = str(data.get("text") or "").strip()
            source_name = str(data.get("source_name") or "Pasted notes")
        audit = acq_diligence.audit_financial_text(deal, raw_text)
        acq_store.save_audit(conn, deal_id, audit, source_name=source_name)
        return jsonify({"ok": True, "audit": audit})
    finally:
        conn.close()


@bp.route("/acquisitions/deal/<int:deal_id>/loi.pdf")
def acquisitions_loi_pdf(deal_id: int):
    conn = acq_store.connect()
    try:
        deal = acq_store.get_deal(conn, deal_id)
    finally:
        conn.close()
    if not deal:
        return jsonify({"ok": False, "error": "Deal not found"}), 404
    pdf_bytes, filename, _ = acq_docs.generate_loi_pdf(deal)
    return Response(pdf_bytes, mimetype="application/pdf", headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@bp.route("/acquisitions/deal/<int:deal_id>/pm-brief.pdf")
def acquisitions_pm_brief_pdf(deal_id: int):
    conn = acq_store.connect()
    try:
        deal = acq_store.get_deal(conn, deal_id)
    finally:
        conn.close()
    if not deal:
        return "Deal not found", 404
    pdf_bytes, filename, _ = acq_docs.generate_pm_handoff_pdf(deal, save_copy=True)
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@bp.route("/api/acquisitions/preset/manistee-real-estate", methods=["POST"])
def acquisitions_manistee_re_preset():
    """1-click preset configuring Manistee County Seller-Financed Real Estate + West Shore Property Management."""
    preset = {
        "ACQ_REGIONS": "Manistee County, Manistee, Onekama, Bear Lake, Filer City, Kaleva, Wellston, Ludington, Michigan",
        "ACQ_ASSET_FOCUS": "real_estate",
        "ACQ_ZERO_DOWN_ONLY": "0",
        "ACQ_NOTE_RATE_PCT": "7.0",
        "ACQ_NOTE_YEARS": "15",
        "ACQ_PM_PARTNER": "West Shore Property Management",
        "ACQ_PM_FEE_PCT": "10.0",
        "ACQ_RE_OPEX_PCT": "30.0",
        "ACQ_CHAMBER_ENABLED": "1",
        "ACQ_FOLLOWUP_ENABLED": "1",
        "ACQ_FOLLOWUP_DAY2": "4",
        "ACQ_FOLLOWUP_DAY3": "10",
    }
    try:
        _save_desk_settings(preset)
        conn = acq_store.connect()
        try:
            re_uw = acq_store.reunderwrite_all(conn)
        finally:
            conn.close()
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    return jsonify({
        "ok": True,
        "preset": preset,
        "reunderwritten": re_uw,
        "message": (
            f"Manistee County Seller-Financed Real Estate + West Shore Property Management preset applied "
            f"(15-yr Land Contract @ 7%, 10% PM fee; re-underwrote {re_uw} deals). Click Scan Brokerages Now to hunt Manistee County listings."
        ),
    })


@bp.route("/acquisitions/buyer-profile.pdf")
def acquisitions_buyer_profile_pdf():
    pdf_bytes, filename, _ = acq_docs.generate_buyer_profile_pdf()
    return Response(pdf_bytes, mimetype="application/pdf", headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@bp.route("/api/acquisitions/summary")
def acquisitions_summary():
    conn = acq_store.connect()
    try:
        stats = acq_store.summary_stats(conn)
        tsum = acq_treasury.treasury_summary(conn)
    finally:
        conn.close()
    return jsonify({"ok": True, "enabled": _cfg("ACQ_AUTOPILOT_ENABLED", "0") == "1", "stats": stats, "treasury": tsum})



def _safe_trading_companion(conn) -> dict[str, Any]:
    try:
        from trading import engine as trading_engine
        return trading_engine.companion_snapshot(conn)
    except Exception:
        return {"mode": "sim", "autopilot_running": False, "equity": 0.0, "day_pl": 0.0, "open_positions": 0, "orders_today": 0}


@bp.route("/api/acquisitions/companion")
def acquisitions_companion_feed():
    """Ultra-lightweight read-only status feed for KaiOS flip-phone companion viewer."""
    conn = acq_store.connect()
    try:
        stats = acq_store.summary_stats(conn)
        subs = acq_store.subsidiary_summary(conn)
        tsum = acq_treasury.treasury_summary(conn)
        guardrails = acq_treasury.evaluate_guardrails(conn)
        ready = acq_store.list_deals(conn, stage="interested", limit=8)
        runs = acq_store.recent_runs(conn, limit=6)
        trading_snap = _safe_trading_companion(conn)
    finally:
        conn.close()
    return jsonify({
        "ok": True,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "autopilot_running": _cfg("ACQ_AUTOPILOT_ENABLED", "0") == "1",
        "stats": {
            "ready_yes": stats["interested"],
            "zero_down": stats["zero_down"],
            "cash_flow_positive": stats["cash_flow_positive"],
            "pursuing": stats["pursuing"],
            "queued": stats["queued"],
            "declined": stats["declined"],
            "sent_today": stats["sent_today"],
            "sms_sent": stats["sms_sent"],
            "forms_submitted": stats["forms_submitted"],
        },
        "subsidiaries": subs,
        "trading": trading_snap,
        "treasury": {
            "active_notes": tsum["active_notes_count"],
            "monthly_notes_total": tsum["monthly_notes_total"],
            "true_free_cash_flow": tsum["true_free_cash_flow"],
            "total_note_balance": tsum["total_note_balance"],
            "note_reserve_months": tsum["note_reserve_months"],
        },
        "guardrails": [
            {"severity": g["severity"], "title": g["title"][:90]} for g in guardrails[:6]
        ],
        "ready_deals": [
            {
                "id": d["id"],
                "title": d["title"][:60],
                "price": d["asking_price"],
                "dscr": d["dscr"],
                "zero_down": bool(d["zero_down"]),
                "phone": d["broker_phone"],
                "email": d["broker_email"],
                "reply": d["reply_snippet"][:140],
            }
            for d in ready
        ],
        "recent_activity": [
            {
                "time": str(r["started_at"])[5:16],
                "kind": r["kind"],
                "new": r["new_count"],
                "sent": r["sent_count"],
                "replies": r["replies_count"],
            }
            for r in runs
        ],
    })


@bp.route("/api/acquisitions/autopilot", methods=["POST"])
def acquisitions_toggle_autopilot():
    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    if enabled:
        smtp_user = _cfg("SMTP_EMAIL", "") or SMTP.get("email", "")
        smtp_pw = _cfg("SMTP_APP_PASSWORD", "") or SMTP.get("password", "")
        if not smtp_user or not smtp_pw:
            return jsonify({
                "ok": False,
                "error": "Save your Gmail/SMTP email & App Password in Settings first so El Grande can email brokers and watch for YES/NO replies.",
            }), 400
    try:
        _save_desk_settings({"ACQ_AUTOPILOT_ENABLED": "1" if enabled else "0"})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    if enabled:
        _ensure_linux_timer_enabled()
        def _kick():
            with _bg_lock:
                _bg_state["running"] = True
                _bg_state["task"] = "autopilot"
            try:
                acq_autopilot.run_tick()
            finally:
                with _bg_lock:
                    _bg_state["running"] = False

        threading.Thread(target=_kick, daemon=True, name="acq-kick").start()
        return jsonify({
            "ok": True,
            "enabled": True,
            "message": "24/7 Acquisition Autopilot is ACTIVE — scanning brokerages + off-market owners, underwriting zero-down cash flow, watching guardrails & replies every 15 minutes.",
        })
    return jsonify({"ok": True, "enabled": False, "message": "24/7 Acquisition Autopilot paused. Existing deals and replies remain saved."})


@bp.route("/api/acquisitions/settings", methods=["POST"])
def acquisitions_save_settings():
    data = request.get_json(silent=True) or {}
    regions = _sanitize_env_line(data.get("regions", "Michigan, Midwest"), sep=", ")
    asset_focus = str(data.get("asset_focus", "both") or "both").strip().lower()
    if asset_focus not in ("both", "business", "real_estate"):
        asset_focus = "both"
    max_price = re.sub(r"[^\d]", "", str(data.get("max_price", "") or ""))
    def _safe_int(raw_val: Any, default: int, lo: int, hi: int) -> str:
        try:
            v = int(float(str(raw_val if raw_val not in (None, "") else default).strip()))
        except (ValueError, TypeError):
            v = default
        return str(max(lo, min(hi, v)))

    daily_cap = _safe_int(data.get("daily_cap"), 15, 1, 100)
    scan_hours = _safe_int(data.get("scan_hours"), 6, 1, 72)
    try:
        note_rate = f"{max(0.0, min(25.0, float(str(data.get('note_rate', '7.0') or '7.0').strip()))):.2f}"
    except (ValueError, TypeError):
        note_rate = "7.00"
    note_years = _safe_int(data.get("note_years"), 10, 1, 30)
    pm_partner = _sanitize_env_line(data.get("pm_partner", "West Shore Property Management")) or "West Shore Property Management"
    try:
        pm_fee_pct = f"{max(0.0, min(30.0, float(str(data.get('pm_fee_pct', '10.0') or '10.0').strip()))):.2f}"
    except (ValueError, TypeError):
        pm_fee_pct = "10.00"
    try:
        re_opex_pct = f"{max(0.0, min(65.0, float(str(data.get('re_opex_pct', '30.0') or '30.0').strip()))):.2f}"
    except (ValueError, TypeError):
        re_opex_pct = "30.00"
    digest_hour = _safe_int(data.get("digest_hour"), 8, 0, 23)
    brokerage_urls = _sanitize_env_line(data.get("brokerage_urls", ""), sep="; ")
    custom_queries = _sanitize_env_line(data.get("custom_queries", ""), sep="; ")
    offmarket_niches = _sanitize_env_line(data.get("offmarket_niches", ""), sep=", ")
    chamber_urls = _sanitize_env_line(data.get("chamber_urls", ""), sep="; ")
    followup_day2 = _safe_int(data.get("followup_day2"), 4, 1, 30)
    followup_day3 = _safe_int(data.get("followup_day3"), 10, max(2, int(followup_day2) + 1), 60)
    alert_email = str(data.get("alert_email", "") or "").strip()
    push_url = str(data.get("push_url", "") or "").strip()
    if push_url and not push_url.startswith(("http://", "https://")):
        return jsonify({"ok": False, "error": "Push URL must start with https:// or http://"}), 400
    for ch in ("\r", "\n", "'", '"', "\\", "%"):
        alert_email = alert_email.replace(ch, "")
        push_url = push_url.replace(ch, "")

    def _flag(key: str, default: str = "0") -> str:
        raw = str(data.get(key, default)).strip().lower()
        return "1" if raw in ("1", "true", "yes", "on") else "0"

    updates = {
        "ACQ_REGIONS": regions or "Michigan, Midwest",
        "ACQ_ASSET_FOCUS": asset_focus,
        "ACQ_ZERO_DOWN_ONLY": _flag("zero_down_only", "0"),
        "ACQ_OFFMARKET_ENABLED": _flag("offmarket_enabled", "0"),
        "ACQ_OFFMARKET_NICHES": offmarket_niches,
        "ACQ_CHAMBER_ENABLED": _flag("chamber_enabled", "1"),
        "ACQ_CHAMBER_URLS": chamber_urls,
        "ACQ_FOLLOWUP_ENABLED": _flag("followup_enabled", "1"),
        "ACQ_FOLLOWUP_DAY2": followup_day2,
        "ACQ_FOLLOWUP_DAY3": followup_day3,
        "ACQ_GUARDRAILS_ENABLED": _flag("guardrails_enabled", "1"),
        "ACQ_SKIP_OVERPRICED": _flag("skip_overpriced", "0"),
        "ACQ_NOTE_RATE_PCT": note_rate,
        "ACQ_NOTE_YEARS": note_years,
        "ACQ_PM_PARTNER": pm_partner,
        "ACQ_PM_FEE_PCT": pm_fee_pct,
        "ACQ_RE_OPEX_PCT": re_opex_pct,
        "ACQ_BROWSER_SCRAPE_ENABLED": _flag("browser_scrape", "0"),
        "ACQ_SMS_ENABLED": _flag("sms_enabled", "0"),
        "ACQ_FORM_SUBMIT_ENABLED": _flag("form_submit", "0"),
        "ACQ_AUTO_SCREEN_REPLY": _flag("auto_screen", "0"),
        "ACQ_DIGEST_ENABLED": _flag("digest_enabled", "1"),
        "ACQ_DIGEST_HOUR": digest_hour,
        "ACQ_MAX_PRICE": max_price,
        "ACQ_DAILY_SEND_CAP": daily_cap,
        "ACQ_SCAN_INTERVAL_HOURS": scan_hours,
        "ACQ_BROKERAGE_URLS": brokerage_urls,
        "ACQ_CUSTOM_QUERIES": custom_queries,
        "ACQ_ALERT_EMAIL": alert_email,
        "ACQ_PUSH_URL": push_url,
    }
    try:
        _save_desk_settings(updates)
        if "offer_template" in data:
            acq_pursuer.save_template(str(data.get("offer_template") or ""))
        conn = acq_store.connect()
        try:
            re_count = acq_store.reunderwrite_all(conn)
        finally:
            conn.close()
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "message": f"Settings saved & re-underwrote {re_count} opportunity(ies)!"})


@bp.route("/api/acquisitions/subsidiaries", methods=["GET", "POST"])
def acquisitions_subsidiaries():
    conn = acq_store.connect()
    try:
        if request.method == "POST":
            data = request.get_json(silent=True) or {}
            sid = acq_store.upsert_subsidiary(conn, data)
            return jsonify({"ok": True, "id": sid, "summary": acq_store.subsidiary_summary(conn)})
        return jsonify({"ok": True, "subsidiaries": acq_store.list_subsidiaries(conn), "summary": acq_store.subsidiary_summary(conn)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    finally:
        conn.close()


@bp.route("/api/acquisitions/subsidiaries/<int:sub_id>/delete", methods=["POST"])
def acquisitions_subsidiary_delete(sub_id: int):
    conn = acq_store.connect()
    try:
        acq_store.delete_subsidiary(conn, sub_id)
    finally:
        conn.close()
    return jsonify({"ok": True})


@bp.route("/api/acquisitions/notes", methods=["GET", "POST"])
def acquisitions_notes():
    conn = acq_store.connect()
    try:
        if request.method == "POST":
            data = request.get_json(silent=True) or {}
            nid = acq_store.upsert_seller_note(conn, data)
            return jsonify({"ok": True, "id": nid, "treasury": acq_treasury.treasury_summary(conn)})
        return jsonify({"ok": True, "notes": acq_store.list_seller_notes(conn), "treasury": acq_treasury.treasury_summary(conn)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    finally:
        conn.close()


@bp.route("/api/acquisitions/notes/<int:note_id>/pay", methods=["POST"])
def acquisitions_note_pay(note_id: int):
    conn = acq_store.connect()
    try:
        res = acq_store.record_note_payment(conn, note_id)
        return jsonify({"ok": True, **res, "treasury": acq_treasury.treasury_summary(conn)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 404
    finally:
        conn.close()


@bp.route("/api/acquisitions/notes/<int:note_id>/delete", methods=["POST"])
def acquisitions_note_delete(note_id: int):
    conn = acq_store.connect()
    try:
        acq_store.delete_seller_note(conn, note_id)
    finally:
        conn.close()
    return jsonify({"ok": True})


@bp.route("/api/acquisitions/scan", methods=["POST"])
def acquisitions_scan_now():
    conn = acq_store.connect()
    try:
        res = acq_scanner.run_brokerage_scan(conn)
    finally:
        conn.close()
    return jsonify({
        "ok": True,
        **res,
        "message": f"Scan complete: {res.get('found', 0)} checked, {res.get('new', 0)} new seller-financing opportunities added.",
    })


@bp.route("/api/acquisitions/offmarket-scan", methods=["POST"])
def acquisitions_offmarket_scan_now():
    conn = acq_store.connect()
    try:
        res = acq_offmarket.run_offmarket_scan(conn)
    finally:
        conn.close()
    return jsonify({
        "ok": True,
        **res,
        "message": (
            f"Off-market scan complete: {res.get('new', 0)} direct retiring-owner target(s) queued "
            f"({res.get('local_new', 0)} local DB, {res.get('web_new', 0)} web, {res.get('chamber_new', 0)} Chamber)."
        ),
    })


@bp.route("/api/acquisitions/chambers/scan", methods=["POST"])
def acquisitions_chambers_scan_now():
    data = request.get_json(silent=True) or {}
    custom = data.get("urls") if isinstance(data.get("urls"), list) else None
    conn = acq_store.connect()
    try:
        res = acq_chambers.scan_chambers(conn, custom_urls=custom)
    finally:
        conn.close()
    return jsonify({
        "ok": True,
        **res,
        "message": (
            f"Chamber harvest complete: scanned {res.get('chambers_scanned', 0)}/{res.get('chambers_total', 0)} Chambers, "
            f"found {res.get('members_found', 0)} members, queued {res.get('new', 0)} new direct targets "
            f"({res.get('aging_owners', 0)} aging/20+ yr owners)."
        ),
    })


@bp.route("/api/acquisitions/check-replies", methods=["POST"])
def acquisitions_check_replies():
    conn = acq_store.connect()
    try:
        res = acq_notifier.check_replies_and_alert(conn)
    finally:
        conn.close()
    return jsonify({
        "ok": True,
        **res,
        "message": f"Checked {res.get('checked', 0)} inbox message(s): {res.get('matched', 0)} broker reply matched, {res.get('alerts', 0)} owner alert(s) sent.",
    })


@bp.route("/api/acquisitions/pursue", methods=["POST"])
def acquisitions_pursue_now():
    conn = acq_store.connect()
    try:
        res = acq_pursuer.pursue_due_deals(conn)
    finally:
        conn.close()
    err_note = f" ({len(res['errors'])} error(s))" if res.get("errors") else ""
    return jsonify({
        "ok": True,
        **res,
        "message": f"Sent {res.get('sent', 0)} seller-financing / off-market inquiry email(s){err_note}.",
    })


@bp.route("/api/acquisitions/multichannel", methods=["POST"])
def acquisitions_multichannel_now():
    conn = acq_store.connect()
    try:
        sms = acq_multi.pursue_sms_deals(conn)
        forms = acq_multi.pursue_contact_forms(conn)
    finally:
        conn.close()
    return jsonify({
        "ok": True,
        "sms": sms,
        "forms": forms,
        "message": f"Multi-channel pass: {sms.get('sent', 0)} SMS sent, {forms.get('submitted', 0)} broker contact form(s) submitted.",
    })


@bp.route("/api/acquisitions/digest", methods=["POST"])
def acquisitions_digest_now():
    conn = acq_store.connect()
    try:
        res = acq_notifier.send_daily_digest(conn)
    finally:
        conn.close()
    return jsonify({
        "ok": True,
        **res,
        "message": "Daily Executive Owner Brief sent!" if res.get("sent") else "Daily Brief logged (configure SMTP email or Push URL in Settings to deliver).",
    })


@bp.route("/api/acquisitions/import", methods=["POST"])
def acquisitions_import():
    data = request.get_json(silent=True) or {}
    raw = str(data.get("text") or "").strip()
    if not raw:
        return jsonify({"ok": False, "error": "Paste at least one listing URL or CSV row."}), 400
    conn = acq_store.connect()
    try:
        res = acq_scanner.import_deals_text(conn, raw)
    finally:
        conn.close()
    return jsonify({
        "ok": True,
        **res,
        "message": f"Imported & underwrote {res.get('imported', 0)} listing(s) ({res.get('new', 0)} new).",
    })


@bp.route("/api/acquisitions/deal/<int:deal_id>/stage", methods=["POST"])
def acquisitions_set_stage(deal_id: int):
    data = request.get_json(silent=True) or {}
    stage = str(data.get("stage") or "").strip().lower()
    if stage not in ("queued", "pursuing", "interested", "info_requested", "under_contract", "declined", "opt_out"):
        return jsonify({"ok": False, "error": "Invalid stage"}), 400
    conn = acq_store.connect()
    try:
        acq_store.update_deal_stage(conn, deal_id, stage)
        if stage in ("interested", "under_contract"):
            acq_store.ensure_diligence_checklist(conn, deal_id)
    finally:
        conn.close()
    return jsonify({"ok": True, "deal_id": deal_id, "stage": stage})
