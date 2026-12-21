"""Flask Blueprint for El Grande Property Auctions — All 83 Michigan Counties,
$1 / No-Minimum Re-Offer Focus & Zero-Interest / Overlooked-Lot Filter.
"""
from __future__ import annotations

import csv
import hashlib
import html
import io
import threading

from flask import Blueprint, Response, jsonify, request

from auctions import scanner as auction_scanner, store as auction_store
from auctions.michigan import ALL_MICHIGAN_COUNTIES, COUNTY_PRESETS, MICHIGAN_COUNTIES_MANISTEE_FIRST, PRIMARY_COUNTY
from auctions.underwriter import underwrite_auction_lot
from webui.theme import EL_GRANDE_CSS, shell_close, shell_open

bp = Blueprint("auctions_ui", __name__)

_AUC_CSS = """
.auc-kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));gap:12px;margin-bottom:16px}
.auc-kpi{background:#009e9a;border:1px solid rgba(255,255,255,.55);border-radius:10px;padding:12px 14px}
.auc-kpi small{display:block;font-size:11px;text-transform:uppercase;letter-spacing:.05em;opacity:.88;font-weight:750}
.auc-kpi strong{display:block;font-size:26px;font-weight:900;margin-top:4px;color:#fff}
.auc-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px}
.auc-field label{display:block;font-size:11px;font-weight:800;letter-spacing:.04em;text-transform:uppercase;margin-bottom:4px}
.auc-field input,.auc-field select,.auc-field textarea{width:100%;box-sizing:border-box}
.auc-table{width:100%;border-collapse:collapse}
.auc-table th,.auc-table td{padding:9px 10px;border-bottom:1px solid rgba(255,255,255,.28);text-align:left;font-size:13px;vertical-align:top}
.auc-table th{font-size:11px;letter-spacing:.05em;text-transform:uppercase;opacity:.9}
.auc-pill{display:inline-block;padding:3px 8px;border-radius:6px;font-size:11px;font-weight:800;background:#00736f;border:1px solid rgba(255,255,255,.45);color:#fff}
.auc-pill.strong{background:#000000;border-color:#fff}
.auc-pill.dollar{background:#000000;border:1.5px solid #00f5eb;color:#00f5eb}
.auc-pill.ghost{background:#005f5c;border:1px solid #fff;color:#fff}
.auc-pill.crowded{background:#c9031e;border-color:#fff;color:#fff}
.auc-pill.pass{background:rgba(0,0,0,.35);opacity:.8}
.auc-flags{margin:6px 0 0 16px;padding:0;font-size:12px;opacity:.92}
.auc-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0}
.calc-out{background:#007a76;border:1px solid rgba(255,255,255,.55);border-radius:8px;padding:12px 14px;margin-top:12px}
"""


def _county_options_html(selected: str, *, include_all: bool = False) -> str:
    opts: list[str] = []
    if include_all:
        opts.append(
            '<option value="all"' + (" selected" if selected.lower() in ("", "all", "all_michigan") else "") + ">All 83 Michigan Counties</option>"
        )
    for c in MICHIGAN_COUNTIES_MANISTEE_FIRST:
        label = f"{c} (Primary)" if c == PRIMARY_COUNTY else c
        sel = " selected" if selected.lower() == c.lower() else ""
        opts.append(f'<option value="{html.escape(c)}"{sel}>{html.escape(label)}</option>')
    return "".join(opts)


def _interest_label(level: str, bids: int, watchers: int) -> tuple[str, str]:
    lvl = (level or "ghost").lower()
    if lvl == "ghost":
        return f"GHOST · {bids} bids / {watchers} eyes", "ghost"
    if lvl == "low":
        return f"LOW INTEREST · {bids} bids / {watchers} eyes", "ghost"
    if lvl == "moderate":
        return f"MODERATE · {bids} bids / {watchers} eyes", ""
    return f"CROWDED · {bids} bids / {watchers} eyes", "crowded"


def _render_auctions_page(
    *,
    f_county: str = "all",
    f_interest: str = "all",
    f_price: str = "all",
    f_status: str = "all",
) -> str:
    dollar_only = f_price == "dollar"
    max_price = None
    if f_price == "500":
        max_price = 500.0
    elif f_price == "1000":
        max_price = 1000.0
    elif f_price == "5000":
        max_price = 5000.0

    with auction_store.connect() as conn:
        if auction_store.dashboard_summary(conn)["total_lots"] == 0:
            auction_scanner.seed_michigan_auction_portals(conn)
        summary = auction_store.dashboard_summary(conn)
        lots = auction_store.list_lots(
            conn,
            status=f_status,
            county=f_county,
            interest=f_interest,
            dollar_only=dollar_only,
            max_price=max_price,
            limit=150,
        )

    auto_on = summary["autopilot_enabled"]
    sel_scan_county = summary["selected_county"] or PRIMARY_COUNTY
    dollar_focus_on = bool(summary["dollar_focus"])

    rows_html = []
    for lot in lots:
        score = int(lot.get("deal_score") or 0)
        pill_cls = "strong" if score >= 75 else ("pass" if lot.get("status") == "passed" else "")
        title = html.escape(str(lot.get("title") or ""))
        url = str(lot.get("url") or "").strip()
        title_link = (
            f'<a href="{html.escape(url)}" target="_blank" rel="noopener" style="color:#fff;font-weight:800">{title}</a>'
            if url.startswith(("http://", "https://"))
            else f"<strong>{title}</strong>"
        )
        bids = int(lot.get("bid_count") or 0)
        watchers = int(lot.get("watcher_count") or 0)
        int_text, int_cls = _interest_label(str(lot.get("interest_level") or "ghost"), bids, watchers)
        dollar_badge = '<span class="auc-pill dollar">$1 / NO-MIN</span> ' if int(lot.get("is_dollar_auction") or 0) == 1 else ""
        flags = lot.get("risk_flags") or []
        flags_html = (
            '<ul class="auc-flags">' + "".join(f"<li>{html.escape(str(f))}</li>" for f in flags[:2]) + "</ul>"
            if flags else ""
        )
        bid_val = max(float(lot.get("current_bid") or 0), float(lot.get("opening_bid") or 0))
        arv_val = float(lot.get("estimated_arv") or 0)
        max_bid = float(lot.get("recommended_max_bid") or 0)
        lot_id = int(lot["id"])
        status = str(lot.get("status") or "watching")
        status_opts = "".join(
            f'<option value="{st}"' + (" selected" if st == status else "") + f">{st.replace('_', ' ').title()}</option>"
            for st in ("watching", "researching", "bid_ready", "won", "passed")
        )
        cur_int = str(lot.get("interest_level") or "ghost")
        int_opts = "".join(
            f'<option value="{lv}"' + (" selected" if lv == cur_int else "") + f">{lbl}</option>"
            for lv, lbl in (
                ("ghost", "Ghost (Nobody)"),
                ("low", "Low (Virtually Nobody)"),
                ("moderate", "Moderate"),
                ("crowded", "Crowded"),
            )
        )
        rows_html.append(f"""
        <tr>
          <td>
            {dollar_badge}{title_link}
            <div style="font-size:12px;opacity:.92;margin-top:4px">
              <strong>{html.escape(str(lot.get('county') or ''))} County, {html.escape(str(lot.get('state') or 'MI'))}</strong> ·
              <span class="auc-pill {int_cls}">{html.escape(int_text)}</span>
              <span class="auc-pill">{html.escape(str(lot.get('property_type') or '').replace('_', ' '))}</span>
              {('· Date: ' + html.escape(str(lot.get('auction_date')))) if lot.get('auction_date') else ''}
            </div>
            {('<div style="font-size:12px;margin-top:3px"><em>Condition:</em> ' + html.escape(str(lot.get('condition_notes'))) + '</div>') if lot.get('condition_notes') else ''}
            <div style="font-size:12px;opacity:.85;margin-top:3px">{html.escape(str(lot.get('summary') or '')[:220])}</div>
            {flags_html}
          </td>
          <td>
            <div><strong>${bid_val:,.0f}</strong></div>
            <div style="font-size:11px;opacity:.85">ARV: {('$' + f'{arv_val:,.0f}') if arv_val > 0 else 'Raw/TBD'}</div>
            <div style="font-size:11px;opacity:.85">Max Bid: {('$' + f'{max_bid:,.0f}') if max_bid > 0 else 'Set Cap'}</div>
          </td>
          <td>
            <span class="auc-pill {pill_cls}">{score}/100</span>
            <div style="font-size:11px;font-weight:800;margin-top:4px">{html.escape(str(lot.get('verdict') or ''))}</div>
          </td>
          <td>
            <select onchange="updateLotField({lot_id}, {{status: this.value}})" style="min-width:126px;margin-bottom:5px">{status_opts}</select><br>
            <select onchange="updateLotField({lot_id}, {{interest_level: this.value}})" style="min-width:126px;margin-bottom:5px">{int_opts}</select><br>
            <button type="button" onclick="deleteLot({lot_id})" style="padding:4px 8px;font-size:11px">Remove</button>
          </td>
        </tr>
        """)

    table_body = "".join(rows_html) or '<tr><td colspan="4">No lots match these filters. Try switching County to <strong>All 83 Michigan Counties</strong> or clicking <strong>Scan Selected County Now</strong>.</td></tr>'

    def _sel(cur: str, val: str) -> str:
        return " selected" if cur == val else ""

    body = f"""
<style>{_AUC_CSS}</style>
<div class="auc-kpis">
  <div class="auc-kpi"><small>Tracked MI Lots</small><strong>{summary['total_lots']}</strong></div>
  <div class="auc-kpi"><small>$1 / No-Min Lots</small><strong>{summary['dollar_lots']}</strong></div>
  <div class="auc-kpi"><small>Zero / Low Interest</small><strong>{summary['low_interest_lots']}</strong></div>
  <div class="auc-kpi"><small>Bid Ready</small><strong>{summary['bid_ready']}</strong></div>
</div>

<section class="card">
  <h2>All 83 Michigan Counties · $1 &amp; Low-Interest Auction Scanner</h2>
  <p style="margin-bottom:10px">Manistee is pinned Primary, with every single Michigan county selectable. Hunt $1–$500 no-minimum tax re-offers, Land Bank dilapidated fixers, and overlooked raw dirt nobody else is watching.</p>
  <div class="auc-grid">
    <div class="auc-field">
      <label for="scanCounty">County to Scan (83 MI Counties)</label>
      <select id="scanCounty">
        {_county_options_html(sel_scan_county, include_all=True)}
      </select>
    </div>
    <div class="auc-field">
      <label for="aucBudget">Target Max Bid ($)</label>
      <input id="aucBudget" type="number" min="1" step="50" value="{int(summary['max_bid_budget'])}">
    </div>
    <div class="auc-field" style="display:flex;align-items:flex-end;padding-bottom:6px">
      <label style="display:flex;gap:8px;align-items:center;cursor:pointer;text-transform:none;font-size:13px">
        <input type="checkbox" id="dollarFocus" style="width:auto" {'checked' if dollar_focus_on else ''}>
        Prioritize $1 / No-Minimum &amp; Zero-Interest Re-Offers
      </label>
    </div>
  </div>
  <div class="auc-bar">
    <button type="button" onclick="saveSettings()">Save Target</button>
    <button type="button" onclick="scanNow()">Scan Selected County Now</button>
    <button type="button" onclick="toggleAutopilot({0 if auto_on else 1})">
      {'Pause 24/7 Autopilot (ON)' if auto_on else 'Start 24/7 Autopilot (OFF)'}
    </button>
    <a href="/api/auctions/export.csv" class="badge" style="text-decoration:none;padding:8px 12px">Export CSV</a>
    <span id="aucMsg" style="font-weight:750"></span>
  </div>
</section>

<section class="card">
  <h2>Filter Watchlist by County, Interest (Eyeballs) &amp; $1 Price Tier</h2>
  <form method="GET" action="/auctions" class="auc-grid">
    <div class="auc-field">
      <label>Michigan County (All 83)</label>
      <select name="county" onchange="this.form.submit()">
        {_county_options_html(f_county, include_all=True)}
      </select>
    </div>
    <div class="auc-field">
      <label>Competition / Interest Level</label>
      <select name="interest" onchange="this.form.submit()">
        <option value="all"{_sel(f_interest, 'all')}>All Interest Levels</option>
        <option value="ghost"{_sel(f_interest, 'ghost')}>Literally Nobody (Ghost · 0 bids)</option>
        <option value="ghost_or_low"{_sel(f_interest, 'ghost_or_low')}>Virtually Nobody (Ghost + Low)</option>
        <option value="low"{_sel(f_interest, 'low')}>Low Interest Only</option>
        <option value="moderate"{_sel(f_interest, 'moderate')}>Moderate Interest</option>
        <option value="crowded"{_sel(f_interest, 'crowded')}>Crowded (Bidding War)</option>
      </select>
    </div>
    <div class="auc-field">
      <label>Price / $1 Auction Tier</label>
      <select name="price" onchange="this.form.submit()">
        <option value="all"{_sel(f_price, 'all')}>All Prices</option>
        <option value="dollar"{_sel(f_price, 'dollar')}>$1 / No-Minimum &amp; Under $500 Only</option>
        <option value="500"{_sel(f_price, '500')}>Under $500</option>
        <option value="1000"{_sel(f_price, '1000')}>Under $1,000</option>
        <option value="5000"{_sel(f_price, '5000')}>Under $5,000</option>
      </select>
    </div>
    <div class="auc-field">
      <label>Status</label>
      <select name="status" onchange="this.form.submit()">
        <option value="all"{_sel(f_status, 'all')}>All Statuses</option>
        <option value="watching"{_sel(f_status, 'watching')}>Watching</option>
        <option value="researching"{_sel(f_status, 'researching')}>Researching</option>
        <option value="bid_ready"{_sel(f_status, 'bid_ready')}>Bid Ready</option>
        <option value="won"{_sel(f_status, 'won')}>Won</option>
        <option value="passed"{_sel(f_status, 'passed')}>Passed</option>
      </select>
    </div>
  </form>
  <div class="auc-bar">
    <a class="badge" href="/auctions?county=Manistee&interest=ghost_or_low&price=dollar" style="text-decoration:none;padding:7px 11px">★ Manistee $1 + Zero-Interest</a>
    <a class="badge" href="/auctions?county=all&interest=ghost&price=dollar" style="text-decoration:none;padding:7px 11px">★ All 83 MI · $1 Ghost Lots</a>
    <a class="badge" href="/auctions?county=all&interest=ghost_or_low" style="text-decoration:none;padding:7px 11px">Virtually Nobody Looking (MI)</a>
    <a class="badge" href="/auctions" style="text-decoration:none;padding:7px 11px">Reset Filters</a>
  </div>
</section>

<section class="card">
  <h2>Property Auction Watchlist ({len(lots)} shown)</h2>
  <div style="overflow-x:auto">
    <table class="auc-table">
      <thead>
        <tr>
          <th>Property / County / Interest</th>
          <th>Bid &amp; Numbers</th>
          <th>Score / Verdict</th>
          <th>Status &amp; Interest</th>
        </tr>
      </thead>
      <tbody>{table_body}</tbody>
    </table>
  </div>
</section>

<section class="card">
  <h2>Add Lot &amp; Instant $1 / Flip / Rental Underwriter</h2>
  <div class="auc-grid">
    <div class="auc-field"><label>Title / Address</label><input id="fTitle" placeholder="Old Fixer House on 0.4ac — No Minimum"></div>
    <div class="auc-field">
      <label>Michigan County</label>
      <select id="fCounty">{_county_options_html(PRIMARY_COUNTY, include_all=False)}</select>
    </div>
    <div class="auc-field">
      <label>Auction Type</label>
      <select id="fAucType">
        <option value="dollar_reoffer">$1 / No-Minimum Re-Offer</option>
        <option value="tax_foreclosure">Tax Foreclosure</option>
        <option value="sheriff_sale">Sheriff Sale</option>
        <option value="hud_foreclosure">HUD Foreclosure</option>
        <option value="government_land">DNR / Land Bank</option>
        <option value="bank_auction">Bank / Private Auction</option>
      </select>
    </div>
    <div class="auc-field">
      <label>Property Type</label>
      <select id="fPropType">
        <option value="dilapidated_fixer">Dilapidated Fixer / As-Is</option>
        <option value="vacant_land">Vacant Land / Dirt</option>
        <option value="single_family">Single Family</option>
        <option value="multi_family">Multi-Family</option>
        <option value="acreage">Acreage</option>
        <option value="lakefront">Lakefront</option>
        <option value="commercial">Commercial</option>
      </select>
    </div>
    <div class="auc-field"><label>Opening / Current Bid ($)</label><input id="fBid" type="number" min="0" value="1"></div>
    <div class="auc-field"><label>Current Bids (#)</label><input id="fBids" type="number" min="0" value="0"></div>
    <div class="auc-field"><label>Watchers / Eyes (#)</label><input id="fWatchers" type="number" min="0" value="0"></div>
    <div class="auc-field"><label>Estimated ARV ($ optional)</label><input id="fArv" type="number" min="0" value="0"></div>
    <div class="auc-field"><label>Estimated Rehab ($ optional)</label><input id="fRehab" type="number" min="0" value="0"></div>
    <div class="auc-field"><label>Est. Monthly Rent ($ optional)</label><input id="fRent" type="number" min="0" value="0"></div>
    <div class="auc-field"><label>Condition Notes</label><input id="fCond" placeholder="Rough roof, overgrown lot, nobody bidding"></div>
    <div class="auc-field"><label>Listing URL</label><input id="fUrl" placeholder="https://www.tax-sale.info/..."></div>
  </div>
  <div class="auc-bar">
    <button type="button" onclick="previewUnderwrite()">Score &amp; Underwrite</button>
    <button type="button" onclick="addLot()">Save Lot to Watchlist</button>
  </div>
  <div id="calcResult" class="calc-out" style="display:none"></div>
</section>

<script>
async function postJson(url, data) {{
  const r = await fetch(url, {{
    method: "POST",
    headers: {{"Content-Type": "application/json"}},
    body: JSON.stringify(data || {{}})
  }});
  return r.json();
}}

async function saveSettings() {{
  const res = await postJson("/api/auctions/settings", {{
    selected_county: document.getElementById("scanCounty").value,
    dollar_focus: document.getElementById("dollarFocus").checked,
    max_bid_budget: Number(document.getElementById("aucBudget").value || 500)
  }});
  document.getElementById("aucMsg").textContent = res.ok ? "Target county & $1 focus saved." : (res.error || "Error");
}}

async function scanNow() {{
  const county = document.getElementById("scanCounty").value;
  const dollar_focus = document.getElementById("dollarFocus").checked;
  const max_bid_budget = Number(document.getElementById("aucBudget").value || 500);
  document.getElementById("aucMsg").textContent = "Scanning " + county + " for property auctions…";
  const res = await postJson("/api/auctions/scan", {{ county, dollar_focus, max_bid_budget }});
  if (res.ok) {{
    document.getElementById("aucMsg").textContent = "Scanned " + res.county + ": " + res.found + " lots (" + res.new + " new). Reloading…";
    setTimeout(() => location.reload(), 600);
  }} else {{
    document.getElementById("aucMsg").textContent = res.error || "Scan failed";
  }}
}}

async function toggleAutopilot(enable) {{
  const res = await postJson("/api/auctions/autopilot", {{ enabled: Boolean(enable) }});
  if (res.ok) location.reload();
}}

function readLotForm() {{
  return {{
    title: document.getElementById("fTitle").value,
    county: document.getElementById("fCounty").value,
    auction_type: document.getElementById("fAucType").value,
    property_type: document.getElementById("fPropType").value,
    opening_bid: Number(document.getElementById("fBid").value || 0),
    current_bid: Number(document.getElementById("fBid").value || 0),
    bid_count: Number(document.getElementById("fBids").value || 0),
    watcher_count: Number(document.getElementById("fWatchers").value || 0),
    estimated_arv: Number(document.getElementById("fArv").value || 0),
    estimated_rehab: Number(document.getElementById("fRehab").value || 0),
    monthly_rent_est: Number(document.getElementById("fRent").value || 0),
    condition_notes: document.getElementById("fCond").value,
    url: document.getElementById("fUrl").value
  }};
}}

async function previewUnderwrite() {{
  const res = await postJson("/api/auctions/underwrite", readLotForm());
  const box = document.getElementById("calcResult");
  box.style.display = "block";
  box.innerHTML = "<strong>" + res.verdict + " (" + res.deal_score + "/100)</strong> · " +
    "Interest: <strong>" + res.interest_level.toUpperCase() + "</strong> · " +
    "$1/No-Min: <strong>" + (res.is_dollar_auction ? "YES" : "NO") + "</strong> · " +
    "Flip Max: $" + Number(res.flip_max_bid).toLocaleString() + " · " +
    "Rental Max (10% Cap): $" + Number(res.rental_max_bid).toLocaleString();
}}

async function addLot() {{
  const payload = readLotForm();
  if (!payload.title.trim()) {{
    document.getElementById("aucMsg").textContent = "Enter a lot title or address first.";
    return;
  }}
  const res = await postJson("/api/auctions/lots", payload);
  if (res.ok) location.reload();
  else document.getElementById("aucMsg").textContent = res.error || "Could not save lot.";
}}

async function updateLotField(id, patch) {{
  await postJson("/api/auctions/lots/" + id, patch);
}}

async function deleteLot(id) {{
  const r = await fetch("/api/auctions/lots/" + id, {{ method: "DELETE" }});
  if (r.ok) location.reload();
}}
</script>
"""
    return (
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>Property Auctions · El Grande</title>'
        f'<style>{EL_GRANDE_CSS}</style></head><body>'
        + shell_open(
            "auctions",
            "Property Auctions — All 83 Michigan Counties",
            "Manistee Primary + Statewide Michigan $1 / No-Minimum Re-Offers, Land Bank Fixers &amp; Zero-Interest Competition Filter.",
        )
        + body
        + shell_close()
        + "</body></html>"
    )


@bp.route("/auctions")
def auctions_page():
    return Response(
        _render_auctions_page(
            f_county=request.args.get("county", "all"),
            f_interest=request.args.get("interest", "all"),
            f_price=request.args.get("price", "all"),
            f_status=request.args.get("status", "all"),
        ),
        mimetype="text/html; charset=utf-8",
    )


@bp.route("/api/auctions/counties")
def auctions_counties_api():
    return jsonify({
        "ok": True,
        "primary": PRIMARY_COUNTY,
        "count": len(ALL_MICHIGAN_COUNTIES),
        "counties": list(MICHIGAN_COUNTIES_MANISTEE_FIRST),
        "presets": {k: list(v) for k, v in COUNTY_PRESETS.items()},
    })


@bp.route("/api/auctions/summary")
def auctions_summary_api():
    with auction_store.connect() as conn:
        return jsonify({"ok": True, **auction_store.dashboard_summary(conn)})


@bp.route("/api/auctions/lots", methods=["GET", "POST"])
def auctions_lots_api():
    if request.method == "GET":
        max_price_raw = request.args.get("max_price", "").strip()
        max_price = float(max_price_raw) if max_price_raw else None
        dollar_only = request.args.get("dollar_only", "").strip().lower() in ("1", "true", "yes")
        with auction_store.connect() as conn:
            lots = auction_store.list_lots(
                conn,
                status=request.args.get("status", ""),
                auction_type=request.args.get("auction_type", ""),
                county=request.args.get("county", ""),
                interest=request.args.get("interest", ""),
                dollar_only=dollar_only,
                max_price=max_price,
            )
        return jsonify({"ok": True, "lots": lots})

    data = request.get_json(force=True, silent=True) or {}
    title = str(data.get("title") or "").strip()
    if not title:
        return jsonify({"ok": False, "error": "Title is required."}), 400
    raw_key = f"manual|{title}|{data.get('url', '')}|{data.get('parcel_id', '')}"
    lot_key = "manual:" + hashlib.sha256(raw_key.lower().encode()).hexdigest()[:16]
    lot_payload = dict(data)
    lot_payload["lot_key"] = lot_key
    with auction_store.connect() as conn:
        lot_id, created = auction_store.upsert_lot(conn, lot_payload)
        lot = auction_store.get_lot(conn, lot_id)
    return jsonify({"ok": True, "created": created, "lot": lot})


@bp.route("/api/auctions/lots/<int:lot_id>", methods=["POST", "DELETE"])
def auctions_lot_detail_api(lot_id: int):
    with auction_store.connect() as conn:
        if request.method == "DELETE":
            deleted = auction_store.delete_lot(conn, lot_id)
            return jsonify({"ok": deleted}), (200 if deleted else 404)
        data = request.get_json(force=True, silent=True) or {}
        updated = auction_store.update_lot_underwriting(
            conn,
            lot_id,
            opening_bid=data.get("opening_bid"),
            current_bid=data.get("current_bid"),
            estimated_arv=data.get("estimated_arv"),
            estimated_rehab=data.get("estimated_rehab"),
            monthly_rent_est=data.get("monthly_rent_est"),
            bid_count=data.get("bid_count"),
            watcher_count=data.get("watcher_count"),
            interest_level=data.get("interest_level"),
            condition_notes=data.get("condition_notes"),
            status=data.get("status"),
            notes=data.get("notes"),
        )
        if not updated:
            return jsonify({"ok": False, "error": "Lot not found."}), 404
        return jsonify({"ok": True, "lot": updated})


@bp.route("/api/auctions/underwrite", methods=["POST"])
def auctions_underwrite_api():
    data = request.get_json(force=True, silent=True) or {}
    res = underwrite_auction_lot(
        opening_bid=float(data.get("opening_bid") or 0.0),
        current_bid=float(data.get("current_bid") or 0.0),
        estimated_arv=float(data.get("estimated_arv") or 0.0),
        estimated_rehab=float(data.get("estimated_rehab") or 0.0),
        monthly_rent_est=float(data.get("monthly_rent_est") or 0.0),
        auction_type=str(data.get("auction_type") or "dollar_reoffer"),
        property_type=str(data.get("property_type") or "dilapidated_fixer"),
        county=str(data.get("county") or PRIMARY_COUNTY),
        bid_count=int(data.get("bid_count") or 0),
        watcher_count=int(data.get("watcher_count") or 0),
        interest_level=str(data.get("interest_level") or ""),
        title=str(data.get("title") or ""),
    )
    return jsonify({"ok": True, **res})


@bp.route("/api/auctions/settings", methods=["POST"])
def auctions_settings_api():
    data = request.get_json(force=True, silent=True) or {}
    with auction_store.connect() as conn:
        if "selected_county" in data:
            auction_store.set_setting(conn, "selected_county", str(data["selected_county"]).strip() or PRIMARY_COUNTY)
        if "target_counties" in data:
            auction_store.set_setting(conn, "target_counties", str(data["target_counties"]).strip())
        if "dollar_focus" in data:
            auction_store.set_setting(conn, "dollar_focus", "1" if data["dollar_focus"] else "0")
        if "max_bid_budget" in data:
            try:
                cap = max(1.0, float(data["max_bid_budget"]))
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Invalid max_bid_budget"}), 400
            auction_store.set_setting(conn, "max_bid_budget", str(cap))
    return jsonify({"ok": True})


@bp.route("/api/auctions/scan", methods=["POST"])
def auctions_scan_api():
    data = request.get_json(force=True, silent=True) or {}
    with auction_store.connect() as conn:
        if data.get("county"):
            auction_store.set_setting(conn, "selected_county", str(data["county"]).strip())
        if "dollar_focus" in data:
            auction_store.set_setting(conn, "dollar_focus", "1" if data["dollar_focus"] else "0")
        if data.get("max_bid_budget") is not None:
            auction_store.set_setting(conn, "max_bid_budget", str(max(1.0, float(data["max_bid_budget"]))))
        res = auction_scanner.scan_property_auctions(
            conn,
            county=str(data.get("county") or "").strip() or None,
            dollar_focus=bool(data["dollar_focus"]) if "dollar_focus" in data else None,
            max_bid_budget=float(data["max_bid_budget"]) if data.get("max_bid_budget") is not None else None,
        )
    return jsonify({"ok": True, **res})


@bp.route("/api/auctions/autopilot", methods=["POST"])
def auctions_autopilot_api():
    data = request.get_json(force=True, silent=True) or {}
    enabled = bool(data.get("enabled", True))
    with auction_store.connect() as conn:
        auction_store.set_setting(conn, "autopilot_enabled", "1" if enabled else "0")
    if enabled:
        auction_scanner.start_auction_autopilot_thread()
        threading.Thread(
            target=_run_one_scan_bg,
            name="el-grande-auction-scan-once",
            daemon=True,
        ).start()
    return jsonify({"ok": True, "enabled": enabled})


def _run_one_scan_bg() -> None:
    try:
        with auction_store.connect() as conn:
            auction_scanner.scan_property_auctions(conn)
    except Exception:
        pass


@bp.route("/api/auctions/export.csv")
def auctions_export_csv():
    with auction_store.connect() as conn:
        lots = auction_store.list_lots(conn, limit=500)
    buf = io.StringIO()
    cols = [
        "id", "title", "county", "state", "auction_type", "property_type",
        "opening_bid", "current_bid", "bid_count", "watcher_count", "interest_level",
        "is_dollar_auction", "condition_notes", "estimated_arv", "estimated_rehab",
        "monthly_rent_est", "flip_max_bid", "rental_max_bid", "recommended_max_bid",
        "pm_cap_rate_pct", "deal_score", "verdict", "auction_date", "status", "url",
    ]
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for lot in lots:
        w.writerow(lot)
    return Response(
        buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="el-grande-property-auctions.csv"'},
    )
