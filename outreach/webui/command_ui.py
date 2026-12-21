"""Flask blueprint for El Grande General Company Command Center (all 6 modules)."""

from __future__ import annotations

import html
import os
import subprocess
import sys
import threading
from typing import Any

from flask import Blueprint, Response, jsonify, request

from command import ops as cmd_ops, scanners as cmd_scanners, store as cmd_store
from config import SMTP
from core.logbook import get_logger
from webui.theme import EL_GRANDE_CSS, shell_close, shell_open

log = get_logger(__name__)

bp = Blueprint("command_ui", __name__)

_CMD_CSS = """
.cmd-tabs{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:16px}
.cmd-tabs a{padding:8px 13px;border-radius:8px;font-size:13px;font-weight:800;text-decoration:none;background:#0b1220;color:#fff;border:1px solid rgba(255,255,255,.35)}
.cmd-tabs a.active{background:#007a76;border-color:#00e5dc;color:#fff}
.cmd-table{width:100%;border-collapse:collapse}
.cmd-table th,.cmd-table td{padding:9px 10px;border-bottom:1px solid rgba(255,255,255,.28);text-align:left;font-size:13px;vertical-align:top}
.cmd-table th{font-size:11px;letter-spacing:.05em;text-transform:uppercase;opacity:.9}
.cmd-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.cmd-field label{display:block;font-size:11px;font-weight:800;letter-spacing:.04em;text-transform:uppercase;margin-bottom:4px}
.cmd-field input,.cmd-field select,.cmd-field textarea{width:100%;box-sizing:border-box}
.cmd-actions{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px;align-items:center}
.cmd-badge{display:inline-block;padding:3px 7px;border-radius:6px;font-size:11px;font-weight:800;color:#fff;border:1px solid rgba(255,255,255,.4)}
"""


def _save_desk_settings(updates: dict[str, str]) -> None:
    try:
        import office_settings  # type: ignore
        office_settings.save(updates)
    except ImportError:
        pass
    for k, v in updates.items():
        os.environ[k] = str(v)


def _cfg(key: str, default: str = "") -> str:
    try:
        import office_settings  # type: ignore
        saved = office_settings.existing()
        if key in saved and str(saved.get(key) or "").strip() != "":
            return str(saved[key]).strip()
    except Exception:
        pass
    return str(os.environ.get(key, default) or default).strip()


def _ensure_linux_timer_enabled() -> None:
    if sys.platform != "linux":
        return
    try:
        subprocess.run(
            ["systemctl", "--user", "enable", "--now", "el-grande-outreach-send.timer"],
            capture_output=True, text=True, timeout=6, check=False,
        )
    except Exception:
        pass


def _tabs_html(active_tab: str) -> str:
    tabs = (
        ("overview", "/command", "Overview & 24/7 Autopilot"),
        ("bids", "/command/bids", "1. Public Bids & RFPs"),
        ("distressed", "/command/distressed", "2. Distressed Real Estate"),
        ("grants", "/command/grants", "3. Rural & Rehab Grants"),
        ("compliance", "/command/compliance", "4. Compliance & Ordinances"),
        ("rentals", "/command/rentals", "5. In-House Rentals Ops"),
        ("surplus", "/command/surplus", "6. Surplus Auctions"),
    )
    links = "".join(
        f'<a href="{href}"' + (' class="active"' if key == active_tab else "") + f">{label}</a>"
        for key, href, label in tabs
    )
    return f'<div class="cmd-tabs">{links}</div>'


def _page_shell(active_tab: str, title: str, subtitle: str, body_html: str) -> str:
    return (
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)} — El Grande Command Center</title>"
        f"<style>{EL_GRANDE_CSS}{_CMD_CSS}</style></head><body>"
        + shell_open("command", title, subtitle)
        + _tabs_html(active_tab)
        + body_html
        + """
<script>
async function cmdPost(url, payload, msgId) {
  const el = document.getElementById(msgId || 'cmd-status');
  if (el) el.textContent = 'Running…';
  try {
    const r = await fetch(url, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload || {})
    });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Action failed');
    if (el) el.textContent = d.message || 'Done — refreshing…';
    setTimeout(() => location.reload(), 650);
  } catch (e) {
    if (el) el.textContent = 'Error: ' + e.message;
  }
}
async function cmdForm(ev, url, msgId) {
  ev.preventDefault();
  const payload = Object.fromEntries(new FormData(ev.target).entries());
  return cmdPost(url, payload, msgId);
}
</script>
"""
        + shell_close()
        + "</body></html>"
    )


# =====================================================================
# OVERVIEW & 24/7 AUTOPILOT
# =====================================================================

@bp.route("/command")
def command_overview():
    conn = cmd_store.connect()
    try:
        stats = cmd_store.overview_stats(conn)
        runs = cmd_store.recent_runs(conn, limit=15)
    finally:
        conn.close()

    enabled = _cfg("CMD_AUTOPILOT_ENABLED", "0") == "1"
    badge_bg = "#0c7c59" if enabled else "#c9031e"
    badge_txt = "24/7 COMMAND AUTOPILOT RUNNING" if enabled else "PAUSED"
    bid_kw = _cfg("CMD_BID_KEYWORDS", cmd_scanners.DEFAULT_BID_KEYWORDS)
    bid_reg = _cfg("CMD_BID_REGIONS", cmd_scanners.DEFAULT_BID_REGIONS)
    sam_key = _cfg("CMD_SAM_API_KEY", "")
    dist_counties = _cfg("CMD_DISTRESSED_COUNTIES", cmd_scanners.DEFAULT_DISTRESSED_COUNTIES)
    surp_kw = _cfg("CMD_SURPLUS_KEYWORDS", cmd_scanners.DEFAULT_SURPLUS_KEYWORDS)
    surp_cap = _cfg("CMD_SURPLUS_MAX_BID", "5000")
    scan_hrs = _cfg("CMD_SCAN_INTERVAL_HOURS", "12")
    alert_email = _cfg("CMD_ALERT_EMAIL", "") or _cfg("ACQ_ALERT_EMAIL", "") or str(SMTP.get("email") or "")
    push_url = _cfg("CMD_PUSH_URL", "") or _cfg("ACQ_PUSH_URL", "")

    run_rows = "".join(
        f"<tr><td>{html.escape(str(r['ended_at']))}</td><td><strong>{html.escape(str(r['kind']).upper())}</strong></td>"
        f"<td>{int(r['found_count'])} found · {int(r['new_count'])} new</td>"
        f"<td>{html.escape(str(r['detail']))}</td></tr>"
        for r in runs
    ) or '<tr><td colspan="4" class="muted">No Command Center scans run yet. Click <strong>Run Full Command Sweep Now</strong> above.</td></tr>'

    net_r = float(stats["rental_net_monthly"])
    body = f"""
<section>
  <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px">
    <div>
      <h2 style="margin:0 0 6px">General Company Command Autopilot</h2>
      <span class="cmd-badge" style="background:{badge_bg};padding:5px 12px;font-size:12px">{badge_txt}</span>
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:10px">
      <button type="button" onclick="cmdPost('/api/command/autopilot',{{enabled:true}})" style="background:#0c7c59;border:2px solid #fff;font-weight:800">Start 24/7 Command Autopilot</button>
      <button type="button" onclick="cmdPost('/api/command/autopilot',{{enabled:false}})" style="background:#c9031e;border:2px solid #fff;font-weight:800">Pause Autopilot</button>
    </div>
  </div>
  <p id="cmd-status" class="hint" style="margin-top:10px">Automates Public Bids, Distressed Real Estate, Rural/Rehab Grants, Michigan Compliance Deadlines, In-House Rental Reminders &amp; Surplus Auctions on one schedule.</p>
  <div class="cmd-actions">
    <button type="button" onclick="cmdPost('/api/command/run-all',{{}})" style="background:#000;border:2px solid #00e5dc;color:#00e5dc;font-weight:900">Run Full Command Sweep Now</button>
    <button type="button" class="secondary" onclick="cmdPost('/api/command/compliance/seed',{{}})">Seed Michigan &amp; Manistee Deadlines</button>
    <button type="button" class="secondary" onclick="cmdPost('/api/command/grants/scan',{{}})">Refresh Rural &amp; Rehab Grants</button>
  </div>
</section>

<div class="cards">
  <a href="/command/bids" class="card" style="text-decoration:none;color:#fff"><strong>{stats['bids_open']}</strong>Public Bids &amp; RFPs</a>
  <a href="/command/distressed" class="card" style="text-decoration:none;color:#fff"><strong>{stats['distressed_open']}</strong>Distressed Properties</a>
  <a href="/command/grants" class="card" style="text-decoration:none;color:#fff"><strong>{stats['grants_open']}</strong>Grants &amp; Cheap Capital</a>
  <a href="/command/compliance" class="card" style="text-decoration:none;color:#fff;background:{'#c9031e' if stats['compliance_overdue'] else ('#b45309' if stats['compliance_due_30d'] else '#005f5c')}"><strong>{stats['compliance_due_30d']}</strong>Deadlines &le;30d ({stats['compliance_active']} active)</a>
  <a href="/command/rentals" class="card" style="text-decoration:none;color:#fff"><strong>{'+' if net_r >= 0 else '-'}${abs(net_r):,.0f}/mo</strong>Rentals ({stats['occupied_units']}/{stats['units']} occ)</a>
  <a href="/command/surplus" class="card" style="text-decoration:none;color:#fff"><strong>{stats['surplus_open']}</strong>Surplus Auctions</a>
</div>

<section>
  <h2>Command Center Target Settings (Expandable Beyond Manistee Anytime)</h2>
  <form onsubmit="cmdForm(event,'/api/command/settings','cmd-save-msg')">
    <div class="cmd-grid">
      <div class="cmd-field"><label>Public Bid Regions</label><input name="bid_regions" value="{html.escape(bid_reg)}"></div>
      <div class="cmd-field"><label>Public Bid Capabilities / Keywords</label><input name="bid_keywords" value="{html.escape(bid_kw)}"></div>
      <div class="cmd-field"><label>Optional SAM.gov Free API Key</label><input name="sam_api_key" value="{html.escape(sam_key)}" placeholder="Leave blank to use live web search"></div>
      <div class="cmd-field"><label>Distressed Property Counties (Start Manistee, Add Any)</label><input name="distressed_counties" value="{html.escape(dist_counties)}"></div>
      <div class="cmd-field"><label>Surplus Auction Keywords</label><input name="surplus_keywords" value="{html.escape(surp_kw)}"></div>
      <div class="cmd-field"><label>Surplus Max Bid Cap ($)</label><input name="surplus_max_bid" type="number" min="100" value="{html.escape(surp_cap)}"></div>
      <div class="cmd-field"><label>Auto-Scan Every (Hours)</label><input name="scan_interval_hours" type="number" min="1" max="168" value="{html.escape(scan_hrs)}"></div>
      <div class="cmd-field"><label>Deadline &amp; Opportunity Alert Email</label><input name="alert_email" type="email" value="{html.escape(alert_email)}"></div>
      <div class="cmd-field"><label>Optional Phone Push URL (ntfy.sh)</label><input name="push_url" value="{html.escape(push_url)}"></div>
    </div>
    <div class="cmd-actions">
      <button type="submit">Save Command Settings</button>
      <span id="cmd-save-msg" class="hint"></span>
    </div>
  </form>
</section>

<section>
  <h2>Recent Command Autopilot Activity</h2>
  <div style="overflow-x:auto">
    <table class="cmd-table">
      <thead><tr><th>Finished</th><th>Module</th><th>Results</th><th>Detail</th></tr></thead>
      <tbody>{run_rows}</tbody>
    </table>
  </div>
</section>
"""
    return _page_shell(
        "overview",
        "General Company Command Center",
        "Public Bids · Distressed Real Estate · Grants · Michigan Compliance · In-House Rentals · Municipal Surplus",
        body,
    )


# =====================================================================
# 1. PUBLIC BIDS & RFPs
# =====================================================================

@bp.route("/command/bids")
def command_bids():
    conn = cmd_store.connect()
    try:
        bids = cmd_store.list_bids(conn)
    finally:
        conn.close()

    rows = ""
    for b in bids:
        bid_id = int(b["id"])
        st = str(b["status"])
        col = "#0c7c59" if st in ("pursuing", "won") else ("#1565c0" if st == "submitted" else ("#4b5563" if st == "skipped" else "#007a76"))
        link = f'<a href="{html.escape(b["url"])}" target="_blank" rel="noopener" style="color:#fff;font-weight:800;text-decoration:underline">{html.escape(b["title"])}</a>' if b.get("url") else f'<strong>{html.escape(b["title"])}</strong>'
        rows += (
            f"<tr>"
            f"<td><span class='cmd-badge' style='background:{col}'>{html.escape(st.upper())}</span>"
            f"<div style='margin-top:5px'>{link}</div>"
            f"<div style='font-size:12px;opacity:.9'>{html.escape(b['agency'])} · {html.escape(b['jurisdiction'])}</div>"
            f"<div style='font-size:12px;opacity:.85;margin-top:3px'>{html.escape(b['summary'])}</div></td>"
            f"<td><strong>{int(b['fit_score'])}/100</strong><div style='font-size:11px'>{html.escape(b['matched_keywords'])}</div></td>"
            f"<td><strong>{html.escape(b['due_date'] or 'Verify')}</strong><div style='font-size:12px'>{html.escape(b['estimated_value'])}</div></td>"
            f"<td><div style='display:flex;flex-wrap:wrap;gap:5px'>"
            f"<a class='btn' href='/command/bids/{bid_id}/cover.pdf' style='padding:5px 8px;font-size:11px;background:#000;border:1px solid #00e5dc;color:#00e5dc'>Bid Cover PDF</a>"
            f"<button type='button' onclick=\"cmdPost('/api/command/bids/{bid_id}/status',{{status:'pursuing'}})\" style='padding:5px 8px;font-size:11px;background:#0c7c59'>Pursue</button>"
            f"<button type='button' onclick=\"cmdPost('/api/command/bids/{bid_id}/status',{{status:'submitted'}})\" style='padding:5px 8px;font-size:11px;background:#1565c0'>Submitted</button>"
            f"<button type='button' onclick=\"cmdPost('/api/command/bids/{bid_id}/status',{{status:'skipped'}})\" style='padding:5px 8px;font-size:11px;background:#c9031e'>Skip</button>"
            f"</div></td></tr>"
        )
    if not rows:
        rows = '<tr><td colspan="4" class="muted">No bids logged yet. Click <strong>Scan Public Bids &amp; RFPs Now</strong> or add one manually below.</td></tr>'

    body = f"""
<section>
  <div class="cmd-actions" style="margin-top:0">
    <button type="button" onclick="cmdPost('/api/command/bids/scan',{{}})" style="background:#000;border:2px solid #00e5dc;color:#00e5dc;font-weight:900">Scan Public Bids &amp; RFPs Now</button>
    <span id="cmd-status" class="hint">Scans Manistee County, City of Manistee, Michigan SIGMA VSS &amp; Federal SAM.gov opportunities.</span>
  </div>
  <div style="overflow-x:auto;margin-top:14px">
    <table class="cmd-table">
      <thead><tr><th>Solicitation / RFP</th><th>Fit Score</th><th>Deadline &amp; Est.</th><th>Actions</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
  </div>
</section>
<section>
  <h2>Log a Municipal / State / Federal Bid Manually</h2>
  <form onsubmit="cmdForm(event,'/api/command/bids/add','bid-add-msg')">
    <div class="cmd-grid">
      <div class="cmd-field"><label>Bid / RFP Title</label><input name="title" required placeholder="Manistee Township Snow Removal & Grounds"></div>
      <div class="cmd-field"><label>Agency / Municipality</label><input name="agency" placeholder="City of Manistee / USFS / MDOT"></div>
      <div class="cmd-field"><label>Deadline (YYYY-MM-DD)</label><input name="due_date" placeholder="2027-03-15"></div>
      <div class="cmd-field"><label>Estimated Value</label><input name="estimated_value" placeholder="$45,000"></div>
      <div class="cmd-field"><label>Notice URL</label><input name="url" placeholder="https://..."></div>
    </div>
    <div class="cmd-actions"><button type="submit">Add Bid to Pipeline</button><span id="bid-add-msg" class="hint"></span></div>
  </form>
</section>
"""
    return _page_shell("bids", "Public Bids & Municipal RFP Hunter", "Local Manistee · Michigan SIGMA VSS · Federal SAM.gov", body)


# =====================================================================
# 2. DISTRESSED REAL ESTATE RADAR
# =====================================================================

@bp.route("/command/distressed")
def command_distressed():
    conn = cmd_store.connect()
    try:
        props = cmd_store.list_distressed(conn)
    finally:
        conn.close()

    rows = ""
    for p in props:
        pid = int(p["id"])
        st = str(p["status"])
        col = "#0c7c59" if st == "pushed" else ("#1565c0" if st == "pursuing" else ("#4b5563" if st == "skipped" else "#b45309"))
        link = f'<a href="{html.escape(p["url"])}" target="_blank" rel="noopener" style="color:#fff;font-weight:800;text-decoration:underline">{html.escape(p["address"])}</a>' if p.get("url") else f'<strong>{html.escape(p["address"])}</strong>'
        mb = f"${int(p['minimum_bid']):,}" if int(p["minimum_bid"] or 0) > 0 else "—"
        av = f"${int(p['assessed_value']):,}" if int(p["assessed_value"] or 0) > 0 else "—"
        pushed_note = f"<div style='font-size:11px;color:#d1fae5;margin-top:3px'>✓ In Acquisitions (Deal #{int(p['pushed_acq_deal_id'])})</div>" if int(p.get("pushed_acq_deal_id") or 0) > 0 else ""
        rows += (
            f"<tr>"
            f"<td><span class='cmd-badge' style='background:{col}'>{html.escape(p['distress_type'].replace('_',' ').upper())}</span>"
            f"<div style='margin-top:5px'>{link}</div>"
            f"<div style='font-size:12px;opacity:.9'>{html.escape(p['county'])}, {html.escape(p['state'])} · {html.escape(p['source'])}</div>"
            f"<div style='font-size:12px;opacity:.85;margin-top:3px'>{html.escape(p['summary'])}</div>{pushed_note}</td>"
            f"<td>Min Bid: <strong>{mb}</strong><div style='font-size:12px'>Assessed: {av}</div><div style='font-size:12px'>Score: <strong>{int(p['equity_score'])}/100</strong></div></td>"
            f"<td>{html.escape(p['sale_date'] or 'TBD')}<div style='font-size:12px'>{html.escape(p['owner_name'])}</div><div style='font-size:11px'>{html.escape(p['owner_contact'])}</div></td>"
            f"<td><div style='display:flex;flex-wrap:wrap;gap:5px'>"
            f"<button type='button' onclick=\"cmdPost('/api/command/distressed/{pid}/push-acq',{{}})\" style='padding:5px 8px;font-size:11px;background:#0c7c59'>Push to Acquisitions</button>"
            f"<a class='btn' href='/command/distressed/{pid}/letter.pdf' style='padding:5px 8px;font-size:11px;background:#000;border:1px solid #fde68a;color:#fde68a'>Owner Letter PDF</a>"
            f"<button type='button' onclick=\"cmdPost('/api/command/distressed/{pid}/status',{{status:'skipped'}})\" style='padding:5px 8px;font-size:11px;background:#c9031e'>Skip</button>"
            f"</div></td></tr>"
        )
    if not rows:
        rows = '<tr><td colspan="4" class="muted">No distressed properties logged yet. Click <strong>Scan Tax/Foreclosure/Probate Now</strong> or log a local county lead below.</td></tr>'

    body = f"""
<section>
  <div class="cmd-actions" style="margin-top:0">
    <button type="button" onclick="cmdPost('/api/command/distressed/scan',{{}})" style="background:#000;border:2px solid #00e5dc;color:#00e5dc;font-weight:900">Scan Tax-Sale, Foreclosure &amp; Probate Now</button>
    <span id="cmd-status" class="hint">Watches Tax-Sale.info, county delinquent lists, sheriff sales &amp; probate notices (Manistee first, any county supported).</span>
  </div>
  <div style="overflow-x:auto;margin-top:14px">
    <table class="cmd-table">
      <thead><tr><th>Property / Notice</th><th>Valuation &amp; Score</th><th>Sale Date &amp; Owner</th><th>Actions</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
  </div>
</section>
<section>
  <h2>Add Off-Market Tax-Delinquent / Probate Lead Manually</h2>
  <form onsubmit="cmdForm(event,'/api/command/distressed/add','dist-add-msg')">
    <div class="cmd-grid">
      <div class="cmd-field"><label>Property Address / Parcel</label><input name="address" required placeholder="412 Maple St, Manistee, MI"></div>
      <div class="cmd-field"><label>County</label><input name="county" value="Manistee County"></div>
      <div class="cmd-field"><label>Distress Type</label>
        <select name="distress_type">
          <option value="tax_delinquent">Tax Delinquent</option>
          <option value="tax_foreclosure">Tax Foreclosure Auction</option>
          <option value="sheriff_sale">Sheriff Mortgage Foreclosure</option>
          <option value="probate">Probate / Estate</option>
        </select>
      </div>
      <div class="cmd-field"><label>Assessed / Market Value ($)</label><input name="assessed_value" type="number" placeholder="145000"></div>
      <div class="cmd-field"><label>Back Taxes / Min Bid ($)</label><input name="minimum_bid" type="number" placeholder="12500"></div>
      <div class="cmd-field"><label>Owner Name</label><input name="owner_name" placeholder="Owner or Estate Name"></div>
      <div class="cmd-field"><label>Owner Email / Phone</label><input name="owner_contact" placeholder="Optional email or phone"></div>
      <div class="cmd-field"><label>Sale / Redemption Date</label><input name="sale_date" placeholder="2027-03-31"></div>
    </div>
    <div class="cmd-actions"><button type="submit">Add Property Lead</button><span id="dist-add-msg" class="hint"></span></div>
  </form>
</section>
"""
    return _page_shell("distressed", "Off-Market Distressed Property Radar", "Tax-Foreclosure · Sheriff Sales · Probate Leads → Direct Land Contract Pipeline", body)


# =====================================================================
# 3. RURAL & REHAB GRANTS / CHEAP CAPITAL
# =====================================================================

@bp.route("/command/grants")
def command_grants():
    conn = cmd_store.connect()
    try:
        grants = cmd_store.list_grants(conn)
    finally:
        conn.close()

    rows = ""
    for g in grants:
        gid = int(g["id"])
        st = str(g["status"])
        col = "#0c7c59" if st in ("applying", "awarded") else ("#1565c0" if st == "submitted" else ("#4b5563" if st == "skipped" else "#007a76"))
        link = f'<a href="{html.escape(g["url"])}" target="_blank" rel="noopener" style="color:#fff;font-weight:800;text-decoration:underline">{html.escape(g["title"])}</a>' if g.get("url") else f'<strong>{html.escape(g["title"])}</strong>'
        rows += (
            f"<tr>"
            f"<td><span class='cmd-badge' style='background:{col}'>{html.escape(st.upper())}</span>"
            f"<div style='margin-top:5px'>{link}</div>"
            f"<div style='font-size:12px;opacity:.9'>{html.escape(g['agency'])} · {html.escape(g['region'])}</div>"
            f"<div style='font-size:12px;opacity:.85;margin-top:3px'>{html.escape(g['eligibility'])}</div></td>"
            f"<td><strong>{html.escape(g['amount_range'])}</strong><div style='font-size:12px'>Fit: {int(g['fit_score'])}/100</div></td>"
            f"<td>{html.escape(g['deadline'])}</td>"
            f"<td><div style='display:flex;flex-wrap:wrap;gap:5px'>"
            f"<button type='button' onclick=\"cmdPost('/api/command/grants/{gid}/status',{{status:'applying'}})\" style='padding:5px 8px;font-size:11px;background:#0c7c59'>Applying</button>"
            f"<button type='button' onclick=\"cmdPost('/api/command/grants/{gid}/status',{{status:'submitted'}})\" style='padding:5px 8px;font-size:11px;background:#1565c0'>Submitted</button>"
            f"<button type='button' onclick=\"cmdPost('/api/command/grants/{gid}/status',{{status:'skipped'}})\" style='padding:5px 8px;font-size:11px;background:#c9031e'>Skip</button>"
            f"</div></td></tr>"
        )
    if not rows:
        rows = '<tr><td colspan="4" class="muted">No grants loaded yet. Click <strong>Scan Grants.gov &amp; Michigan Programs Now</strong> above.</td></tr>'

    body = f"""
<section>
  <div class="cmd-actions" style="margin-top:0">
    <button type="button" onclick="cmdPost('/api/command/grants/scan',{{}})" style="background:#000;border:2px solid #00e5dc;color:#00e5dc;font-weight:900">Scan Grants.gov &amp; Michigan Rural Programs Now</button>
    <span id="cmd-status" class="hint">Pulls live USDA Rural Development, MSHDA Housing Rehab, MEDC Match on Main &amp; Grants.gov opportunities.</span>
  </div>
  <div style="overflow-x:auto;margin-top:14px">
    <table class="cmd-table">
      <thead><tr><th>Program &amp; Eligibility</th><th>Funding &amp; Fit</th><th>Deadline</th><th>Actions</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
  </div>
</section>
"""
    return _page_shell("grants", "Rural & Rehab Grant / Cheap-Capital Hunter", "USDA Rural Development · MSHDA · MEDC · Grants.gov", body)


# =====================================================================
# 4. COMPLIANCE & RENTAL ORDINANCE TRACKER
# =====================================================================

@bp.route("/command/compliance")
def command_compliance():
    conn = cmd_store.connect()
    try:
        items = cmd_store.list_compliance(conn, include_done=False)
    finally:
        conn.close()

    rows = ""
    for c in items:
        cid = int(c["id"])
        dl = int(c["days_left"])
        if dl < 0:
            urg_bg, urg_txt = "#c9031e", f"OVERDUE ({abs(dl)}d)"
        elif dl <= 7:
            urg_bg, urg_txt = "#c9031e", f"DUE IN {dl}d"
        elif dl <= 30:
            urg_bg, urg_txt = "#b45309", f"IN {dl} DAYS"
        else:
            urg_bg, urg_txt = "#0c7c59", f"IN {dl} DAYS"
        url_btn = f'<a class="btn" href="{html.escape(c["filing_url"])}" target="_blank" rel="noopener" style="padding:5px 8px;font-size:11px;background:#000;border:1px solid #00e5dc;color:#00e5dc">Portal</a>' if c.get("filing_url") else ""
        cost_str = f"${float(c['estimated_cost']):,.2f}" if float(c.get("estimated_cost") or 0) > 0 else "—"
        rows += (
            f"<tr>"
            f"<td><span class='cmd-badge' style='background:{urg_bg}'>{urg_txt}</span>"
            f"<div style='margin-top:5px'><strong>{html.escape(c['title'])}</strong></div>"
            f"<div style='font-size:12px;opacity:.9'>{html.escape(c['entity_name'])} · {html.escape(c['jurisdiction'])}</div>"
            f"<div style='font-size:11px;opacity:.85;margin-top:3px'>{html.escape(c['notes'])}</div></td>"
            f"<td><strong>{html.escape(c['due_date'])}</strong><div style='font-size:11px'>{html.escape(c['recurrence'].upper())}</div></td>"
            f"<td>{cost_str}</td>"
            f"<td><div style='display:flex;flex-wrap:wrap;gap:5px'>{url_btn}"
            f"<button type='button' onclick=\"cmdPost('/api/command/compliance/{cid}/complete',{{}})\" style='padding:5px 8px;font-size:11px;background:#0c7c59'>Mark Filed / Roll Next</button>"
            f"<button type='button' onclick=\"cmdPost('/api/command/compliance/{cid}/delete',{{}})\" style='padding:5px 8px;font-size:11px;background:#c9031e'>Delete</button>"
            f"</div></td></tr>"
        )
    if not rows:
        rows = '<tr><td colspan="4" class="muted">No compliance deadlines yet. Click <strong>Seed Michigan &amp; Manistee Annual Deadlines</strong> above!</td></tr>'

    body = f"""
<section>
  <div class="cmd-actions" style="margin-top:0">
    <button type="button" onclick="cmdPost('/api/command/compliance/seed',{{}})" style="background:#000;border:2px solid #00e5dc;color:#00e5dc;font-weight:900">Seed Michigan &amp; Manistee Annual Deadlines (+ Sync Seller Notes)</button>
    <button type="button" class="secondary" onclick="cmdPost('/api/command/compliance/check-alerts',{{}})">Run 60/30/7-Day Alert Check Now</button>
    <span id="cmd-status" class="hint">Auto-alerts at 60, 30, 7, and 0 days before every LLC filing, county tax bill, rental inspection, or note balloon.</span>
  </div>
  <div style="overflow-x:auto;margin-top:14px">
    <table class="cmd-table">
      <thead><tr><th>Filing / Requirement</th><th>Due Date</th><th>Est. Fee</th><th>Actions</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
  </div>
</section>
<section>
  <h2>Add LLC, Property Tax, Rental Ordinance, Insurance or Balloon Deadline</h2>
  <form onsubmit="cmdForm(event,'/api/command/compliance/add','comp-add-msg')">
    <div class="cmd-grid">
      <div class="cmd-field"><label>Entity / Property Name</label><input name="entity_name" value="Tomey General Company LLC" required></div>
      <div class="cmd-field"><label>Category</label>
        <select name="category">
          <option value="lara_llc">Michigan LARA LLC Filing</option>
          <option value="property_tax">County Property Tax</option>
          <option value="rental_ordinance">Rental Code / Inspection</option>
          <option value="insurance">Insurance Renewal</option>
          <option value="seller_note">Seller Note / Balloon</option>
          <option value="license">Trade / Business License</option>
        </select>
      </div>
      <div class="cmd-field"><label>Deadline Title</label><input name="title" required placeholder="412 Maple LLC Annual Statement"></div>
      <div class="cmd-field"><label>Due Date (YYYY-MM-DD)</label><input name="due_date" type="date" required></div>
      <div class="cmd-field"><label>Recurrence</label>
        <select name="recurrence">
          <option value="annual">Annual (Auto-Roll)</option>
          <option value="quarterly">Quarterly</option>
          <option value="monthly">Monthly</option>
          <option value="once">One-Time</option>
        </select>
      </div>
      <div class="cmd-field"><label>Estimated Cost ($)</label><input name="estimated_cost" type="number" step="0.01" value="25"></div>
      <div class="cmd-field"><label>Filing Portal URL</label><input name="filing_url" placeholder="https://cofs.lara.state.mi.us/"></div>
      <div class="cmd-field"><label>Notes</label><input name="notes" placeholder="Local code notes or account #"></div>
    </div>
    <div class="cmd-actions"><button type="submit">Add Compliance Deadline</button><span id="comp-add-msg" class="hint"></span></div>
  </form>
</section>
"""
    return _page_shell("compliance", "Holding-Company Compliance & Rental Ordinance Tracker", "Michigan LARA · Manistee Property Taxes · Rental Inspections · Insurance · Seller-Note Balloons", body)


# =====================================================================
# 5. IN-HOUSE PROPERTY & TENANT OPERATIONS
# =====================================================================

@bp.route("/command/rentals")
def command_rentals():
    conn = cmd_store.connect()
    try:
        port = cmd_store.rental_portfolio_summary(conn)
    finally:
        conn.close()

    prop_opts = "".join(f'<option value="{int(p["id"])}">{html.escape(p["name"])} ({html.escape(p["county"])})</option>' for p in port["properties"]) or '<option value="">Add a property first</option>'

    prop_rows = ""
    for p in port["properties"]:
        pid = int(p["id"])
        is_pm = p["management_mode"] == "west_shore_pm"
        mode_badge = f"<span class='cmd-badge' style='background:#b45309'>{html.escape(p['pm_partner'])} ({float(p['pm_fee_pct']):.0f}%)</span>" if is_pm else "<span class='cmd-badge' style='background:#0c7c59'>IN-HOUSE MANAGED (0% PM FEE)</span>"
        switch_btn = (
            f"<button type='button' onclick=\"cmdPost('/api/command/rentals/property/{pid}/mode',{{mode:'in_house'}})\" style='padding:5px 8px;font-size:11px;background:#0c7c59'>Bring In-House</button>"
            if is_pm
            else f"<button type='button' onclick=\"cmdPost('/api/command/rentals/property/{pid}/mode',{{mode:'west_shore_pm'}})\" style='padding:5px 8px;font-size:11px;background:#b45309'>Assign to West Shore PM</button>"
        )
        net_p = float(p["monthly_net"])
        unit_list = "".join(
            f"<div style='font-size:12px;margin-top:3px'>• <strong>{html.escape(u['unit_label'])}</strong> ({html.escape(u['beds_baths'] or 'Unit')}): "
            f"${float(u['monthly_rent']):,.0f}/mo — {html.escape(u['tenant_name'] or 'VACANT')}</div>"
            for u in p["units"]
        ) or "<div class='muted' style='font-size:12px'>No units added yet.</div>"
        prop_rows += (
            f"<tr><td>{mode_badge}<div style='margin-top:5px'><strong>{html.escape(p['name'])}</strong></div>"
            f"<div style='font-size:12px;opacity:.9'>{html.escape(p['address'])} · {html.escape(p['county'])}</div>"
            f"<div style='font-size:11px;opacity:.85'>{html.escape(p['entity_name'])}</div>{unit_list}</td>"
            f"<td>Gross: <strong>${float(p['occupied_rent']):,.0f}/mo</strong><div style='font-size:12px'>PM Fee: ${float(p['monthly_pm_fee']):,.0f}/mo</div>"
            f"<div style='font-size:12px'>Debt+Tax/Ins: ${float(p['monthly_debt_service']) + float(p['monthly_tax_ins']):,.0f}/mo</div></td>"
            f"<td style='font-weight:900;color:{'#d1fae5' if net_p >= 0 else '#fecaca'}'>{'+' if net_p >= 0 else '-'}${abs(net_p):,.0f}/mo</td>"
            f"<td>{switch_btn}</td></tr>"
        )
    if not prop_rows:
        prop_rows = '<tr><td colspan="4" class="muted">No rental properties added yet. Add your first Manistee County property below (start under West Shore PM, switch to In-House in 1 click anytime).</td></tr>'

    ledger_rows = ""
    for l in port["ledger"]:
        lid = int(l["id"])
        st = str(l["status"])
        col = "#0c7c59" if st == "paid" else ("#b45309" if st == "partial" else "#c9031e")
        pay_btn = "" if st == "paid" else f"<button type='button' onclick=\"cmdPost('/api/command/rentals/ledger/{lid}/paid',{{}})\" style='padding:4px 8px;font-size:11px;background:#0c7c59'>Mark Paid</button>"
        ledger_rows += (
            f"<tr><td><strong>{html.escape(l['property_name'])} — {html.escape(l['unit_label'])}</strong><div style='font-size:12px'>{html.escape(l['tenant_name'])}</div></td>"
            f"<td>${float(l['amount_due']):,.2f}</td><td>${float(l['amount_paid']):,.2f}</td>"
            f"<td><span class='cmd-badge' style='background:{col}'>{html.escape(st.upper())}</span></td><td>{pay_btn}</td></tr>"
        )
    if not ledger_rows:
        ledger_rows = '<tr><td colspan="5" class="muted">No occupied units billed for this month yet.</td></tr>'

    ticket_rows = ""
    for t in port["tickets"]:
        tid = int(t["id"])
        st = str(t["status"])
        col = "#0c7c59" if st == "done" else ("#1565c0" if st == "in_progress" else "#c9031e")
        wo_ref = f"<div style='font-size:11px;color:#00e5dc'>Job Desk: {html.escape(t['desk_work_order_ref'])}</div>" if t.get("desk_work_order_ref") else ""
        ticket_rows += (
            f"<tr><td><span class='cmd-badge' style='background:{col}'>{html.escape(st.upper())}</span> <strong>{html.escape(t['title'])}</strong>"
            f"<div style='font-size:12px'>{html.escape(t['property_name'])} · Priority: {html.escape(t['priority'].upper())} · Est: ${float(t['estimated_cost']):,.0f}</div>{wo_ref}</td>"
            f"<td><div style='display:flex;gap:5px;flex-wrap:wrap'>"
            f"<button type='button' onclick=\"cmdPost('/api/command/rentals/ticket/{tid}/push-desk',{{}})\" style='padding:4px 8px;font-size:11px;background:#1565c0'>Send to Job Desk</button>"
            f"<button type='button' onclick=\"cmdPost('/api/command/rentals/ticket/{tid}/status',{{status:'done'}})\" style='padding:4px 8px;font-size:11px;background:#0c7c59'>Done</button>"
            f"</div></td></tr>"
        )
    if not ticket_rows:
        ticket_rows = '<tr><td colspan="2" class="muted">No maintenance tickets open.</td></tr>'

    body = f"""
<div class="cards">
  <div class="card"><strong>{port['total_properties']}</strong>Properties ({port['occupied_units']}/{port['total_units']} Occupied)</div>
  <div class="card"><strong>${port['monthly_gross_occupied']:,.0f}/mo</strong>Gross Occupied Rent</div>
  <div class="card"><strong>${port['monthly_pm_fees']:,.0f}/mo</strong>Current PM Fees</div>
  <div class="card" style="background:{'#0c7c59' if port['monthly_net_cashflow'] >= 0 else '#c9031e'}"><strong>{'+' if port['monthly_net_cashflow'] >= 0 else '-'}${abs(port['monthly_net_cashflow']):,.0f}/mo</strong>Net Portfolio Cash Flow</div>
  <div class="card"><strong>${port['rent_collected']:,.0f} / ${port['rent_billed']:,.0f}</strong>{html.escape(port['period_ym'])} Rent Collected</div>
</div>

<section>
  <div class="cmd-actions" style="margin-top:0">
    <button type="button" onclick="cmdPost('/api/command/rentals/reminders',{{}})" style="background:#000;border:2px solid #00e5dc;color:#00e5dc;font-weight:900">Send In-House Rent Reminders Now</button>
    <span id="cmd-status" class="hint">Only emails tenants on properties set to <strong>In-House Managed</strong> — never interferes with West Shore PM units.</span>
  </div>
  <h2 style="margin-top:14px">Rental Properties &amp; Management Transition Bridge</h2>
  <div style="overflow-x:auto"><table class="cmd-table"><thead><tr><th>Property &amp; Units</th><th>Monthly Economics</th><th>Net Cash Flow</th><th>Management</th></tr></thead><tbody>{prop_rows}</tbody></table></div>
</section>

<section>
  <h2>Monthly Rent Roll ({html.escape(port['period_ym'])})</h2>
  <div style="overflow-x:auto"><table class="cmd-table"><thead><tr><th>Unit &amp; Tenant</th><th>Due</th><th>Paid</th><th>Status</th><th>Action</th></tr></thead><tbody>{ledger_rows}</tbody></table></div>
</section>

<section>
  <h2>Maintenance Tickets (Wired to Job Desk Work Orders)</h2>
  <div style="overflow-x:auto"><table class="cmd-table"><thead><tr><th>Ticket</th><th>Actions</th></tr></thead><tbody>{ticket_rows}</tbody></table></div>
  <form onsubmit="cmdForm(event,'/api/command/rentals/ticket/add','tkt-msg')" style="margin-top:12px">
    <div class="cmd-grid">
      <div class="cmd-field"><label>Property</label><select name="property_id">{prop_opts}</select></div>
      <div class="cmd-field"><label>Issue / Repair</label><input name="title" required placeholder="Unit B water heater valve leak"></div>
      <div class="cmd-field"><label>Priority</label><select name="priority"><option value="normal">Normal</option><option value="urgent">Urgent</option><option value="low">Low</option></select></div>
      <div class="cmd-field"><label>Est. Cost ($)</label><input name="estimated_cost" type="number" step="0.01" value="0"></div>
    </div>
    <div class="cmd-actions"><button type="submit">Log Maintenance Ticket</button><span id="tkt-msg" class="hint"></span></div>
  </form>
</section>

<section>
  <h2>Add Property &amp; Units</h2>
  <form onsubmit="cmdForm(event,'/api/command/rentals/property/add','prop-add-msg')">
    <div class="cmd-grid">
      <div class="cmd-field"><label>Property Nickname</label><input name="name" required placeholder="Manistee River Duplex"></div>
      <div class="cmd-field"><label>Street Address</label><input name="address" required placeholder="412 Maple St, Manistee, MI"></div>
      <div class="cmd-field"><label>County</label><input name="county" value="Manistee County"></div>
      <div class="cmd-field"><label>Holding LLC</label><input name="entity_name" value="Tomey General Company LLC"></div>
      <div class="cmd-field"><label>Management Mode</label>
        <select name="management_mode">
          <option value="west_shore_pm">West Shore Property Management (Launch)</option>
          <option value="in_house">In-House Managed (Tomey General Co.)</option>
        </select>
      </div>
      <div class="cmd-field"><label>PM Fee (%)</label><input name="pm_fee_pct" type="number" step="0.5" value="10"></div>
      <div class="cmd-field"><label>Monthly Land Contract / Note ($)</label><input name="monthly_debt_service" type="number" step="0.01" value="0"></div>
      <div class="cmd-field"><label>Monthly Taxes + Insurance ($)</label><input name="monthly_tax_ins" type="number" step="0.01" value="0"></div>
    </div>
    <div class="cmd-actions"><button type="submit">Add Rental Property</button><span id="prop-add-msg" class="hint"></span></div>
  </form>

  <form onsubmit="cmdForm(event,'/api/command/rentals/unit/add','unit-add-msg')" style="margin-top:16px">
    <div class="cmd-grid">
      <div class="cmd-field"><label>Property</label><select name="property_id">{prop_opts}</select></div>
      <div class="cmd-field"><label>Unit Label</label><input name="unit_label" required placeholder="Unit A"></div>
      <div class="cmd-field"><label>Beds / Baths</label><input name="beds_baths" placeholder="2bd / 1ba"></div>
      <div class="cmd-field"><label>Monthly Rent ($)</label><input name="monthly_rent" type="number" step="0.01" required placeholder="1250"></div>
      <div class="cmd-field"><label>Tenant Name (Blank = Vacant)</label><input name="tenant_name" placeholder="Tenant Full Name"></div>
      <div class="cmd-field"><label>Tenant Email</label><input name="tenant_email" type="email" placeholder="tenant@example.com"></div>
      <div class="cmd-field"><label>Lease End (YYYY-MM-DD)</label><input name="lease_end" type="date"></div>
    </div>
    <div class="cmd-actions"><button type="submit">Add Unit / Lease</button><span id="unit-add-msg" class="hint"></span></div>
  </form>
</section>
"""
    return _page_shell("rentals", "In-House Property & Tenant Operations", "Launch with West Shore PM → Transition Units In-House in 1 Click When Ready", body)


# =====================================================================
# 6. GOVERNMENT & MUNICIPAL SURPLUS AUCTIONS
# =====================================================================

@bp.route("/command/surplus")
def command_surplus():
    conn = cmd_store.connect()
    try:
        lots = cmd_store.list_surplus(conn)
    finally:
        conn.close()

    rows = ""
    for s in lots:
        sid = int(s["id"])
        st = str(s["status"])
        col = "#0c7c59" if st in ("bidding", "won") else ("#4b5563" if st == "passed" else "#007a76")
        link = f'<a href="{html.escape(s["url"])}" target="_blank" rel="noopener" style="color:#fff;font-weight:800;text-decoration:underline">{html.escape(s["title"])}</a>' if s.get("url") else f'<strong>{html.escape(s["title"])}</strong>'
        cb = f"${float(s['current_bid']):,.2f}" if float(s["current_bid"] or 0) > 0 else "See Lot"
        cap = f"${float(s['max_bid_cap']):,.0f}" if float(s["max_bid_cap"] or 0) > 0 else "—"
        rows += (
            f"<tr><td><span class='cmd-badge' style='background:{col}'>{html.escape(st.upper())}</span>"
            f"<div style='margin-top:5px'>{link}</div>"
            f"<div style='font-size:12px;opacity:.9'>{html.escape(s['platform'])} · {html.escape(s['location'])}</div>"
            f"<div style='font-size:12px;opacity:.85;margin-top:3px'>{html.escape(s['summary'])}</div></td>"
            f"<td>Current: <strong>{cb}</strong><div style='font-size:12px'>Max Cap: {cap}</div><div style='font-size:12px'>Score: <strong>{int(s['deal_score'])}/100</strong></div></td>"
            f"<td>{html.escape(s['closes_at'] or 'Check Lot')}<div style='font-size:11px'>{html.escape(s['matched_keyword'])}</div></td>"
            f"<td><div style='display:flex;gap:5px;flex-wrap:wrap'>"
            f"<button type='button' onclick=\"cmdPost('/api/command/surplus/{sid}/status',{{status:'bidding'}})\" style='padding:5px 8px;font-size:11px;background:#0c7c59'>Bidding</button>"
            f"<button type='button' onclick=\"cmdPost('/api/command/surplus/{sid}/status',{{status:'won'}})\" style='padding:5px 8px;font-size:11px;background:#1565c0'>Won</button>"
            f"<button type='button' onclick=\"cmdPost('/api/command/surplus/{sid}/status',{{status:'passed'}})\" style='padding:5px 8px;font-size:11px;background:#c9031e'>Pass</button>"
            f"</div></td></tr>"
        )
    if not rows:
        rows = '<tr><td colspan="4" class="muted">No surplus lots watched yet. Click <strong>Scan Michigan Surplus Auctions Now</strong> above.</td></tr>'

    body = f"""
<section>
  <div class="cmd-actions" style="margin-top:0">
    <button type="button" onclick="cmdPost('/api/command/surplus/scan',{{}})" style="background:#000;border:2px solid #00e5dc;color:#00e5dc;font-weight:900">Scan Michigan Surplus Auctions Now</button>
    <span id="cmd-status" class="hint">Watches GovDeals, PublicSurplus, GSA Auctions &amp; Michigan MiBid for undervalued trucks, tools, equipment &amp; property.</span>
  </div>
  <div style="overflow-x:auto;margin-top:14px">
    <table class="cmd-table">
      <thead><tr><th>Surplus Lot</th><th>Bid &amp; Cap</th><th>Closes &amp; Keyword</th><th>Actions</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
  </div>
</section>
"""
    return _page_shell("surplus", "Government & Municipal Surplus Auction Watcher", "GovDeals · Michigan MiBid · PublicSurplus · GSA Auctions", body)


# =====================================================================
# API & PDF ENDPOINTS
# =====================================================================

@bp.route("/api/command/autopilot", methods=["POST"])
def api_command_autopilot():
    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    _save_desk_settings({"CMD_AUTOPILOT_ENABLED": "1" if enabled else "0"})
    if enabled:
        _ensure_linux_timer_enabled()
        threading.Thread(target=lambda: cmd_ops.run_command_tick(force=False), daemon=True).start()
    return jsonify({
        "ok": True,
        "enabled": enabled,
        "message": "24/7 Command Autopilot ACTIVE — scanning bids, distressed property, grants, compliance & surplus automatically." if enabled else "Command Autopilot paused.",
    })


@bp.route("/api/command/settings", methods=["POST"])
def api_command_settings():
    data = request.get_json(silent=True) or {}
    updates = {
        "CMD_BID_REGIONS": str(data.get("bid_regions") or cmd_scanners.DEFAULT_BID_REGIONS).strip(),
        "CMD_BID_KEYWORDS": str(data.get("bid_keywords") or cmd_scanners.DEFAULT_BID_KEYWORDS).strip(),
        "CMD_SAM_API_KEY": str(data.get("sam_api_key") or "").strip(),
        "CMD_DISTRESSED_COUNTIES": str(data.get("distressed_counties") or cmd_scanners.DEFAULT_DISTRESSED_COUNTIES).strip(),
        "CMD_SURPLUS_KEYWORDS": str(data.get("surplus_keywords") or cmd_scanners.DEFAULT_SURPLUS_KEYWORDS).strip(),
        "CMD_SURPLUS_MAX_BID": str(data.get("surplus_max_bid") or "5000").strip(),
        "CMD_SCAN_INTERVAL_HOURS": str(data.get("scan_interval_hours") or "12").strip(),
        "CMD_ALERT_EMAIL": str(data.get("alert_email") or "").strip(),
        "CMD_PUSH_URL": str(data.get("push_url") or "").strip(),
    }
    _save_desk_settings(updates)
    return jsonify({"ok": True, "message": "Command Center settings saved!"})


@bp.route("/api/command/run-all", methods=["POST"])
def api_command_run_all():
    res = cmd_ops.run_command_tick(force=True)
    return jsonify({"ok": True, "summary": res, "message": "Full Command Sweep complete across all 6 modules!"})


@bp.route("/api/command/bids/scan", methods=["POST"])
def api_bids_scan():
    conn = cmd_store.connect()
    try:
        res = cmd_scanners.scan_public_bids(conn)
    finally:
        conn.close()
    return jsonify({"ok": True, **res, "message": f"Bid scan complete: {res['found']} found, {res['new']} new."})


@bp.route("/api/command/bids/add", methods=["POST"])
def api_bids_add():
    data = request.get_json(silent=True) or {}
    title = str(data.get("title") or "").strip()
    if not title:
        return jsonify({"ok": False, "error": "Title required"}), 400
    conn = cmd_store.connect()
    try:
        bid_id, _ = cmd_store.upsert_bid(conn, {
            "bid_key": cmd_scanners._key("manual-bid", str(data.get("url") or ""), title),
            "title": title,
            "agency": str(data.get("agency") or "Local Municipality"),
            "jurisdiction": "Michigan",
            "source": "manual",
            "url": str(data.get("url") or ""),
            "due_date": str(data.get("due_date") or ""),
            "estimated_value": str(data.get("estimated_value") or ""),
            "fit_score": 85,
            "status": "pursuing",
        })
    finally:
        conn.close()
    return jsonify({"ok": True, "id": bid_id, "message": f"Added bid #{bid_id}."})


@bp.route("/api/command/bids/<int:bid_id>/status", methods=["POST"])
def api_bids_status(bid_id: int):
    st = str((request.get_json(silent=True) or {}).get("status") or "")
    conn = cmd_store.connect()
    try:
        ok = cmd_store.set_bid_status(conn, bid_id, st)
    finally:
        conn.close()
    return jsonify({"ok": ok, "message": f"Bid marked {st.upper()}."}) if ok else (jsonify({"ok": False, "error": "Invalid status"}), 400)


@bp.route("/command/bids/<int:bid_id>/cover.pdf")
def command_bid_cover_pdf(bid_id: int):
    conn = cmd_store.connect()
    try:
        bid = cmd_store.get_bid(conn, bid_id)
    finally:
        conn.close()
    if not bid:
        return "Bid not found", 404
    pdf_bytes, fname, _ = cmd_ops.generate_bid_cover_pdf(bid, save_copy=True)
    return Response(pdf_bytes, mimetype="application/pdf", headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@bp.route("/api/command/distressed/scan", methods=["POST"])
def api_distressed_scan():
    conn = cmd_store.connect()
    try:
        res = cmd_scanners.scan_distressed_properties(conn)
    finally:
        conn.close()
    return jsonify({"ok": True, **res, "message": f"Distressed scan complete: {res['found']} found, {res['new']} new."})


@bp.route("/api/command/distressed/add", methods=["POST"])
def api_distressed_add():
    data = request.get_json(silent=True) or {}
    addr = str(data.get("address") or "").strip()
    if not addr:
        return jsonify({"ok": False, "error": "Address required"}), 400
    assessed = int(float(data.get("assessed_value") or 0))
    min_bid = int(float(data.get("minimum_bid") or 0))
    county = str(data.get("county") or "Manistee County").strip()
    conn = cmd_store.connect()
    try:
        pid, _ = cmd_store.upsert_distressed(conn, {
            "prop_key": cmd_scanners._key("manual-dist", county, addr),
            "address": addr,
            "county": county,
            "state": "MI",
            "distress_type": str(data.get("distress_type") or "tax_delinquent"),
            "source": "manual",
            "owner_name": str(data.get("owner_name") or ""),
            "owner_contact": str(data.get("owner_contact") or ""),
            "assessed_value": assessed,
            "minimum_bid": min_bid,
            "sale_date": str(data.get("sale_date") or ""),
            "equity_score": cmd_scanners.score_distressed_equity(addr, assessed, min_bid, [county]),
        })
    finally:
        conn.close()
    return jsonify({"ok": True, "id": pid, "message": f"Added distressed lead #{pid}."})


@bp.route("/api/command/distressed/<int:prop_id>/push-acq", methods=["POST"])
def api_distressed_push(prop_id: int):
    conn = cmd_store.connect()
    try:
        ok, deal_id, msg = cmd_scanners.push_distressed_to_acquisitions(conn, prop_id)
    finally:
        conn.close()
    return jsonify({"ok": ok, "deal_id": deal_id, "message": msg}) if ok else (jsonify({"ok": False, "error": msg}), 404)


@bp.route("/api/command/distressed/<int:prop_id>/status", methods=["POST"])
def api_distressed_status(prop_id: int):
    st = str((request.get_json(silent=True) or {}).get("status") or "")
    conn = cmd_store.connect()
    try:
        ok = cmd_store.set_distressed_status(conn, prop_id, st)
    finally:
        conn.close()
    return jsonify({"ok": ok, "message": f"Updated status to {st}."}) if ok else (jsonify({"ok": False, "error": "Invalid"}), 400)


@bp.route("/command/distressed/<int:prop_id>/letter.pdf")
def command_distressed_letter_pdf(prop_id: int):
    conn = cmd_store.connect()
    try:
        prop = cmd_store.get_distressed(conn, prop_id)
    finally:
        conn.close()
    if not prop:
        return "Property not found", 404
    pdf_bytes, fname, _ = cmd_ops.generate_distressed_letter_pdf(prop, save_copy=True)
    return Response(pdf_bytes, mimetype="application/pdf", headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@bp.route("/api/command/grants/scan", methods=["POST"])
def api_grants_scan():
    conn = cmd_store.connect()
    try:
        res = cmd_scanners.scan_grants(conn)
    finally:
        conn.close()
    return jsonify({"ok": True, **res, "message": f"Grants refreshed: {res['found']} checked, {res['new']} new."})


@bp.route("/api/command/grants/<int:grant_id>/status", methods=["POST"])
def api_grants_status(grant_id: int):
    st = str((request.get_json(silent=True) or {}).get("status") or "")
    conn = cmd_store.connect()
    try:
        ok = cmd_store.set_grant_status(conn, grant_id, st)
    finally:
        conn.close()
    return jsonify({"ok": ok, "message": f"Grant marked {st.upper()}."}) if ok else (jsonify({"ok": False, "error": "Invalid"}), 400)


@bp.route("/api/command/compliance/seed", methods=["POST"])
def api_compliance_seed():
    conn = cmd_store.connect()
    try:
        res = cmd_ops.seed_michigan_manistee_deadlines(conn)
    finally:
        conn.close()
    return jsonify({"ok": True, **res, "message": f"Michigan & Manistee deadlines synced ({res['added']} newly added)."})


@bp.route("/api/command/compliance/check-alerts", methods=["POST"])
def api_compliance_alerts():
    conn = cmd_store.connect()
    try:
        res = cmd_ops.check_compliance_alerts(conn)
    finally:
        conn.close()
    return jsonify({"ok": True, **res, "message": f"Checked deadlines: {res['alerted']} new alert(s) triggered."})


@bp.route("/api/command/compliance/add", methods=["POST"])
def api_compliance_add():
    data = request.get_json(silent=True) or {}
    title = str(data.get("title") or "").strip()
    due = str(data.get("due_date") or "").strip()
    if not (title and due):
        return jsonify({"ok": False, "error": "Title and due date required"}), 400
    conn = cmd_store.connect()
    try:
        cid, _ = cmd_store.upsert_compliance(conn, {
            "item_key": cmd_scanners._key("comp", due, f"{data.get('entity_name','')}|{title}"),
            "entity_name": str(data.get("entity_name") or "Tomey General Company LLC"),
            "category": str(data.get("category") or "lara_llc"),
            "title": title,
            "due_date": due,
            "recurrence": str(data.get("recurrence") or "annual"),
            "estimated_cost": float(data.get("estimated_cost") or 0.0),
            "filing_url": str(data.get("filing_url") or ""),
            "notes": str(data.get("notes") or ""),
        })
    finally:
        conn.close()
    return jsonify({"ok": True, "id": cid, "message": "Compliance deadline added."})


@bp.route("/api/command/compliance/<int:item_id>/complete", methods=["POST"])
def api_compliance_complete(item_id: int):
    conn = cmd_store.connect()
    try:
        upd = cmd_store.complete_compliance(conn, item_id)
    finally:
        conn.close()
    if not upd:
        return jsonify({"ok": False, "error": "Not found"}), 404
    return jsonify({"ok": True, "item": upd, "message": f"Completed! Next due date: {upd['due_date']}."})


@bp.route("/api/command/compliance/<int:item_id>/delete", methods=["POST"])
def api_compliance_delete(item_id: int):
    conn = cmd_store.connect()
    try:
        ok = cmd_store.delete_compliance(conn, item_id)
    finally:
        conn.close()
    return jsonify({"ok": ok, "message": "Deleted."})


@bp.route("/api/command/rentals/property/add", methods=["POST"])
def api_rentals_prop_add():
    data = request.get_json(silent=True) or {}
    if not str(data.get("name") or "").strip():
        return jsonify({"ok": False, "error": "Property name required"}), 400
    conn = cmd_store.connect()
    try:
        pid = cmd_store.add_property(conn, data)
    finally:
        conn.close()
    return jsonify({"ok": True, "id": pid, "message": f"Added rental property #{pid}."})


@bp.route("/api/command/rentals/property/<int:prop_id>/mode", methods=["POST"])
def api_rentals_prop_mode(prop_id: int):
    mode = str((request.get_json(silent=True) or {}).get("mode") or "")
    conn = cmd_store.connect()
    try:
        ok = cmd_store.toggle_property_management_mode(conn, prop_id, mode)
    finally:
        conn.close()
    return jsonify({"ok": ok, "message": f"Management mode switched to {mode}."}) if ok else (jsonify({"ok": False, "error": "Invalid mode"}), 400)


@bp.route("/api/command/rentals/unit/add", methods=["POST"])
def api_rentals_unit_add():
    data = request.get_json(silent=True) or {}
    if not data.get("property_id"):
        return jsonify({"ok": False, "error": "Add a property first"}), 400
    conn = cmd_store.connect()
    try:
        uid = cmd_store.add_unit(conn, data)
        cmd_store.ensure_monthly_rent_ledger(conn)
    finally:
        conn.close()
    return jsonify({"ok": True, "id": uid, "message": f"Unit #{uid} added."})


@bp.route("/api/command/rentals/ledger/<int:ledger_id>/paid", methods=["POST"])
def api_rentals_ledger_paid(ledger_id: int):
    conn = cmd_store.connect()
    try:
        ok = cmd_store.mark_rent_paid(conn, ledger_id)
    finally:
        conn.close()
    return jsonify({"ok": ok, "message": "Rent marked PAID."})


@bp.route("/api/command/rentals/reminders", methods=["POST"])
def api_rentals_reminders():
    conn = cmd_store.connect()
    try:
        res = cmd_ops.send_due_rent_reminders(conn)
    finally:
        conn.close()
    return jsonify({"ok": True, **res, "message": f"Rent reminders: {res['sent']} sent ({res['eligible']} eligible in-house)."})


@bp.route("/api/command/rentals/ticket/add", methods=["POST"])
def api_rentals_ticket_add():
    data = request.get_json(silent=True) or {}
    if not data.get("property_id") or not str(data.get("title") or "").strip():
        return jsonify({"ok": False, "error": "Property and issue required"}), 400
    conn = cmd_store.connect()
    try:
        tid = cmd_store.add_maintenance_ticket(conn, data)
    finally:
        conn.close()
    return jsonify({"ok": True, "id": tid, "message": f"Maintenance ticket #{tid} logged."})


@bp.route("/api/command/rentals/ticket/<int:ticket_id>/push-desk", methods=["POST"])
def api_rentals_ticket_push(ticket_id: int):
    conn = cmd_store.connect()
    try:
        ok, msg = cmd_ops.push_maintenance_to_job_desk(conn, ticket_id)
    finally:
        conn.close()
    return jsonify({"ok": ok, "message": msg}) if ok else (jsonify({"ok": False, "error": msg}), 404)


@bp.route("/api/command/rentals/ticket/<int:ticket_id>/status", methods=["POST"])
def api_rentals_ticket_status(ticket_id: int):
    st = str((request.get_json(silent=True) or {}).get("status") or "")
    conn = cmd_store.connect()
    try:
        ok = cmd_store.set_maintenance_status(conn, ticket_id, st)
    finally:
        conn.close()
    return jsonify({"ok": ok, "message": f"Ticket marked {st.upper()}."})


@bp.route("/api/command/surplus/scan", methods=["POST"])
def api_surplus_scan():
    conn = cmd_store.connect()
    try:
        res = cmd_scanners.scan_surplus_auctions(conn)
    finally:
        conn.close()
    return jsonify({"ok": True, **res, "message": f"Surplus scan complete: {res['found']} found, {res['new']} new."})


@bp.route("/api/command/surplus/<int:lot_id>/status", methods=["POST"])
def api_surplus_status(lot_id: int):
    data = request.get_json(silent=True) or {}
    st = str(data.get("status") or "")
    conn = cmd_store.connect()
    try:
        ok = cmd_store.set_surplus_status(conn, lot_id, st)
    finally:
        conn.close()
    return jsonify({"ok": ok, "message": f"Lot marked {st.upper()}."}) if ok else (jsonify({"ok": False, "error": "Invalid"}), 400)
