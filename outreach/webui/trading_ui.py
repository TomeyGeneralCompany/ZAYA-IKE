"""El Grande Stock Trader web workspace (/trading) & JSON APIs.

Built for Tomey General Company LLC — matches El Grande's pure black (#000000),
teal (#00beb6 / #00c4bf), and red (#c9031e) palette.
Supports both aggressive 2-way short-term intraday scalping (LONG & SHORT,
market-wide movers, leveraged/inverse ETFs, $1 -> $100 % compounding, trailing
stops, fast 60s polling) AND long-term daily strategies.
"""

from __future__ import annotations

import html
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from flask import Blueprint, Response, jsonify, request

from trading import backtester, broker, engine, intelligence, market_data, screener, store as trading_store
from webui.theme import EL_GRANDE_CSS, shell_close, shell_open

_DESK_DIR = Path(__file__).resolve().parents[2] / "integrations" / "all_by_devoll"

bp = Blueprint("trading", __name__)

_TRADING_KEYS = (
    "TRADING_AUTOPILOT_ENABLED",
    "TRADING_MODE",
    "TRADING_STRATEGY",
    "TRADING_ALLOW_SHORT",
    "TRADING_DISCOVER_MOVERS",
    "TRADING_INCLUDE_LEVERAGED",
    "TRADING_SIZING_MODE",
    "TRADING_POSITION_SIZE_PCT",
    "TRADING_MAX_ORDER_USD",
    "TRADING_MAX_POSITIONS",
    "TRADING_MAX_DAILY_ORDERS",
    "TRADING_MIN_CASH_RESERVE_USD",
    "TRADING_DAILY_LOSS_LIMIT_PCT",
    "TRADING_STOP_LOSS_PCT",
    "TRADING_TAKE_PROFIT_PCT",
    "TRADING_TRAILING_STOP_PCT",
    "TRADING_FLATTEN_EOD",
    "TRADING_PDT_GUARD",
    "TRADING_POLL_SECONDS",
    "TRADING_DAILY_TARGET_USD",
    "TRADING_TARGET_RESET_BASE_USD",
    "TRADING_TARGET_ACTION",
    "TRADING_USE_LIVE_INTEL",
    "TRADING_MIN_RR_RATIO",
    "TRADING_MAX_SPREAD_PCT",
    "TRADING_TIME_STOP_MINUTES",
    "TRADING_ROTATE_ENABLED",
    "TRADING_SPRINTER_MODE",
    "TRADING_SPRINTER_START_USD",
    "TRADING_USE_WEBSOCKET",
    "TRADING_PREMARKET_SCAN",
    "TRADING_USE_CAUSAL_GRAPH",
    "TRADING_USE_BRACKET_ORDERS",
    "TRADING_RESPECT_SETTLED_CASH",
    "TRADING_SMALL_CAP_FOCUS",
    "TRADING_INCLUDE_PENNY_STOCKS",
    "TRADING_BAR_INTERVAL",
    "TRADING_PER_TRADE_PROFIT_USD",
    "ALPACA_API_KEY",
    "ALPACA_API_SECRET",
)

_STRATEGY_LABELS = {
    "hayek_velocity_1m": "Hayekian 1-Min High-Velocity Sequential (Long-Only Small-Cap Bursts)",
    "hayek_price_discovery": "Hayekian Price-Discovery (5-Min Relative Dispersion + Order-Flow + Efficiency)",
    "intraday_scalp_both": "2-Way Intraday Scalp (VWAP + EMA 9/21 + MACD + RVOL)",
    "orb_breakout": "Opening Range Breakout (ORB 15m + RVOL + VWAP)",
    "vwap_reversion": "VWAP Stretch Snapback (±1.8σ + RSI 7)",
    "momentum_sma": "Long-Term Trend Momentum (SMA 20/50 + RSI 14)",
    "mean_reversion_rsi": "Long-Term Oversold Bounce (RSI <= 36)",
    "dividend_dca": "Long-Term Cash-Sweep DCA",
}


def _import_office_settings():
    try:
        import office_settings
        return office_settings
    except ImportError:
        if _DESK_DIR.is_dir() and str(_DESK_DIR) not in sys.path:
            sys.path.insert(0, str(_DESK_DIR))
        import office_settings
        return office_settings


def _load_saved_settings() -> dict[str, str]:
    try:
        return _import_office_settings().existing()
    except Exception:
        return {}


def _save_desk_settings(updates: dict[str, str]) -> None:
    try:
        _import_office_settings().save(updates)
    except ImportError:
        pass
    for k, v in updates.items():
        os.environ[k] = v


def _sync_trading_env() -> None:
    saved = _load_saved_settings()
    for k in _TRADING_KEYS:
        if k not in os.environ and saved.get(k):
            os.environ[k] = saved[k]


def _ensure_linux_timer_enabled() -> None:
    if sys.platform != "linux":
        return
    try:
        subprocess.run(
            ["systemctl", "--user", "enable", "--now", "el-grande-outreach-send.timer"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _safe_float(raw: Any, default: float, lo: float, hi: float) -> str:
    try:
        v = float(str(raw if raw not in (None, "") else default).strip())
    except (ValueError, TypeError):
        v = default
    return f"{max(lo, min(hi, v)):.2f}"


def _safe_int(raw: Any, default: int, lo: int, hi: int) -> str:
    try:
        v = int(float(str(raw if raw not in (None, "") else default).strip()))
    except (ValueError, TypeError):
        v = default
    return str(max(lo, min(hi, v)))


def _safe_bool_str(raw: Any, default: bool) -> str:
    if raw is None or str(raw).strip() == "":
        return "1" if default else "0"
    return "1" if str(raw).strip().lower() in ("1", "true", "yes", "on") else "0"


def _sig_badge(sig: str) -> str:
    s = str(sig or "HOLD").upper()
    if s == "BUY":
        return '<span style="padding:3px 9px;border-radius:6px;background:#0c7c59;color:#fff;font-weight:900;font-size:11px">BUY LONG</span>'
    if s == "SHORT":
        return '<span style="padding:3px 9px;border-radius:6px;background:#c9031e;color:#fff;font-weight:900;font-size:11px">SHORT</span>'
    if s == "SELL":
        return '<span style="padding:3px 9px;border-radius:6px;background:#b45309;color:#fff;font-weight:900;font-size:11px">EXIT</span>'
    return '<span style="padding:3px 9px;border-radius:6px;background:#1f2937;color:#fff;font-weight:800;font-size:11px">HOLD</span>'


def _side_badge(side: str) -> str:
    s = str(side or "long").lower()
    if s == "short":
        return '<span style="padding:2px 8px;border-radius:4px;background:#c9031e;color:#fff;font-weight:900;font-size:11px">SHORT</span>'
    return '<span style="padding:2px 8px;border-radius:4px;background:#0c7c59;color:#fff;font-weight:900;font-size:11px">LONG</span>'


def _conviction_badge(conv: float) -> str:
    c = float(conv or 0.0)
    if c >= 25.0:
        col = "#7bf5c7"
    elif c <= -25.0:
        col = "#ffb3bc"
    else:
        col = "#cbd5e1"
    return f'<span style="color:{col};font-weight:800;font-size:12px">{c:+.0f}</span>'


def _fmt_money(v: float) -> str:
    return f"${float(v):,.2f}"


def _render_trading_page() -> str:
    _sync_trading_env()
    rules = engine.active_rules()
    mode = rules["mode"]
    enabled = rules["enabled"]
    is_short_term = bool(rules.get("is_short_term"))

    conn = trading_store.connect()
    try:
        acct = broker.get_account(conn, mode=mode)
        positions = broker.list_positions(conn, mode=mode) if acct.get("connected") else []
        watchlist = trading_store.list_watchlist(conn)
        orders = trading_store.list_orders(conn, limit=30)
        runs = trading_store.recent_runs(conn, limit=8)
        orders_today = trading_store.orders_today_count(conn, mode=mode)
        sweeps = trading_store.list_profit_sweeps(conn, mode=mode, limit=15)
        vault_total = trading_store.total_swept_profit(conn, mode=mode)
        target_locked = trading_store.target_hit_today(conn, mode=mode)
        macro_state = trading_store.load_macro_state(conn)
        pos_contexts = trading_store.list_position_contexts(conn)
        perf_summary = trading_store.performance_summary(conn, mode=mode)
        sprinter_sess = (
            trading_store.get_or_create_sprinter_session(
                conn,
                mode=mode,
                starting_equity=rules["sprinter_start_usd"],
                target_usd=rules["daily_target_usd"],
            )
            if rules.get("sprinter_mode")
            else None
        )
        ws_state = market_data.stream_status()
        premarket_leaders = trading_store.load_premarket_cache(conn, limit=10)
        causal_top = trading_store.list_top_causal_biases(conn, limit=10)
        closed_trades = trading_store.list_closed_trades(conn, mode=mode, limit=20)
    finally:
        conn.close()

    next_order_usd = engine.compute_order_notional(acct, rules, sprinter_session=sprinter_sess)
    long_cnt = sum(1 for p in positions if str(p.get("side") or "long").lower() != "short")
    short_cnt = sum(1 for p in positions if str(p.get("side") or "long").lower() == "short")

    mkt_open = broker.is_market_open(mode)
    mkt_badge = (
        '<span style="padding:4px 10px;border-radius:6px;background:#0c7c59;color:#fff;font-weight:800;font-size:12px">US MARKET OPEN</span>'
        if mkt_open else
        '<span style="padding:4px 10px;border-radius:6px;background:#374151;color:#fff;font-weight:800;font-size:12px">US MARKET CLOSED</span>'
    )
    if mode == "live":
        mode_badge = '<span style="padding:4px 10px;border-radius:6px;background:#c9031e;color:#fff;font-weight:900;font-size:12px">ALPACA LIVE MONEY</span>'
    elif mode == "paper":
        mode_badge = '<span style="padding:4px 10px;border-radius:6px;background:#0369a1;color:#fff;font-weight:900;font-size:12px">ALPACA PAPER</span>'
    else:
        mode_badge = '<span style="padding:4px 10px;border-radius:6px;background:#007a76;color:#fff;font-weight:900;font-size:12px">BUILT-IN SIMULATOR</span>'

    iv_lbl = str(rules.get("bar_interval") or "1m").upper()
    dir_lbl = "2-WAY LONG/SHORT" if rules.get("allow_short") else "LONG-ONLY SEQUENTIAL"
    mode_prefix = "HIGH-VELOCITY" if iv_lbl == "1M" else "SHORT-TERM"
    horizon_badge = (
        f'<span style="padding:4px 10px;border-radius:6px;background:#111827;border:1px solid #00beb6;color:#00e5dc;font-weight:900;font-size:12px">{mode_prefix} {iv_lbl} · {dir_lbl}</span>'
        if is_short_term else
        '<span style="padding:4px 10px;border-radius:6px;background:#111827;border:1px solid #94a3b8;color:#e2e8f0;font-weight:800;font-size:12px">LONG-TERM DAILY</span>'
    )

    auto_badge = (
        '<span id="tr-badge" style="padding:4px 11px;border-radius:6px;background:#0c7c59;color:#fff;font-weight:900;font-size:12px">TRADING AUTOPILOT ON</span>'
        if enabled else
        '<span id="tr-badge" style="padding:4px 11px;border-radius:6px;background:#c9031e;color:#fff;font-weight:900;font-size:12px">TRADING PAUSED</span>'
    )
    target_badge = (
        '<span style="padding:4px 10px;border-radius:6px;background:#0c7c59;border:1px solid #7bf5c7;color:#fff;font-weight:900;font-size:12px">TARGET HIT &amp; SWEPT TODAY</span>'
        if target_locked else ""
    )

    err_banner = ""
    if not acct.get("connected"):
        err_banner = (
            f'<div style="margin-bottom:14px;padding:12px 14px;border-radius:8px;background:#5c0814;border:1px solid #ff7b8a;color:#fff">'
            f'<strong>Brokerage Connection Notice:</strong> {html.escape(str(acct.get("error") or "Configure Alpaca API keys below or use Built-In Simulator."))}'
            f'</div>'
        )

    # Open positions rows (with active 1-sentence Trade Thesis, Target/Stop & ETA)
    pos_rows = ""
    for p in positions:
        pl = float(p.get("unrealized_pl") or 0.0)
        pl_col = "#7bf5c7" if pl >= 0 else "#ffb3bc"
        sym_esc = html.escape(str(p["symbol"]))
        side = str(p.get("side") or "long").lower()
        close_lbl = "Cover Short" if side == "short" else "Close Long"
        ctx = pos_contexts.get(str(p["symbol"]).upper()) or {}
        tp_px = float(ctx.get("target_price") or 0.0)
        sl_px = float(ctx.get("stop_price") or 0.0)
        eta_m = int(ctx.get("est_minutes") or 0)
        thesis_txt = str(ctx.get("thesis_text") or "").strip()
        lvl_line = ""
        if tp_px > 0 and sl_px > 0:
            eta_s = f" · ETA ~{eta_m}m" if 0 < eta_m < 360 else ""
            lvl_line = f"<div style='font-size:11px;color:#93f5ee;font-weight:700'>Target ${tp_px:,.2f} · Stop ${sl_px:,.2f}{eta_s}</div>"
        thesis_cell = (
            f"{lvl_line}<div style='font-size:11px;opacity:.9;margin-top:2px'>{html.escape(thesis_txt or 'Active position tracked with stop/trailing & time-stop protection')}</div>"
        )
        pos_rows += (
            f"<tr>"
            f"<td><strong>{sym_esc}</strong></td>"
            f"<td>{_side_badge(side)}</td>"
            f"<td>{float(p['qty']):.4f}</td>"
            f"<td>${float(p['avg_entry_price']):,.2f} → ${float(p['current_price']):,.2f}</td>"
            f"<td><strong>${float(p['market_value']):,.2f}</strong></td>"
            f"<td style='color:{pl_col};font-weight:800'>${pl:+,.2f} ({float(p['unrealized_plpc']):+.2f}%)</td>"
            f"<td>{thesis_cell}</td>"
            f"<td><button type='button' onclick=\"placeOrder('{sym_esc}','sell')\" style='padding:5px 10px;font-size:12px;background:#c9031e'>{close_lbl}</button></td>"
            f"</tr>"
        )
    if not pos_rows:
        pos_rows = (
            "<tr><td colspan='8' class='muted'>No open positions yet. Click "
            "<strong>Scan Movers &amp; Signals Now</strong> and test a Long/Short entry or turn Autopilot ON.</td></tr>"
        )

    # Closed-trade feedback analytics & ledger
    bucket_chips = ""
    for b in perf_summary.get("by_bucket") or []:
        b_bg = "#5c0814" if b.get("throttled") else ("#083b2e" if float(b.get("avg_r") or 0.0) >= 0 else "#1f2937")
        b_bd = "#ff7b8a" if b.get("throttled") else "#00beb6"
        th_tag = " · THROTTLED" if b.get("throttled") else ""
        bucket_chips += (
            f"<div style='padding:6px 10px;border-radius:8px;background:{b_bg};border:1px solid {b_bd};font-size:12px'>"
            f"<strong>{html.escape(str(b['bucket']))}</strong> · {b['trades']} tr · WR {b['win_rate_pct']:.0f}% · Avg {b['avg_r']:+.2f}R{th_tag}"
            f"</div>"
        )
    if not bucket_chips:
        bucket_chips = "<span class='muted' style='font-size:12px'>Feedback loop learns automatically after your first closed trade (Bayesian multiplier 0.65x–1.25x &amp; auto-throttle on bleeding setups).</span>"

    closed_rows = ""
    for ct in closed_trades:
        c_pnl = float(ct.get("pnl_usd") or 0.0)
        c_col = "#7bf5c7" if c_pnl >= 0 else "#ffb3bc"
        closed_rows += (
            f"<tr>"
            f"<td style='white-space:nowrap;font-size:12px'>{html.escape(str(ct.get('closed_at') or '')[:16].replace('T',' '))}</td>"
            f"<td><strong>{html.escape(str(ct.get('symbol') or ''))}</strong> {_side_badge(ct.get('side') or 'long')}</td>"
            f"<td>${float(ct.get('entry_price') or 0):,.2f} → ${float(ct.get('exit_price') or 0):,.2f}</td>"
            f"<td style='color:{c_col};font-weight:800'>${c_pnl:+,.2f} ({float(ct.get('pnl_pct') or 0):+.2f}%) · {float(ct.get('r_multiple') or 0):+.2f}R</td>"
            f"<td style='font-size:12px'>{float(ct.get('hold_minutes') or 0):.0f}m · {html.escape(str(ct.get('session_bucket') or ''))}</td>"
            f"<td style='font-size:12px'>{html.escape(str(ct.get('exit_reason') or ''))}"
            + (f"<div style='font-size:11px;opacity:.75;margin-top:2px'>{html.escape(str(ct.get('thesis_text') or ''))}</div>" if ct.get("thesis_text") else "")
            + "</td></tr>"
        )
    if not closed_rows:
        closed_rows = "<tr><td colspan='6' class='muted'>No closed trades recorded yet in this mode.</td></tr>"

    # Watchlist & live movers rows
    wl_rows = ""
    order_btn_lbl = f"${next_order_usd:.2f}" if next_order_usd < 10.0 else f"${next_order_usd:,.0f}"
    for w in watchlist:
        sym = html.escape(str(w["symbol"]))
        px_val = float(w.get("last_price") or 0.0)
        px = f"${px_val:,.2f}" if px_val > 0 else "—"
        chg_v = float(w.get("change_pct") or 0.0)
        chg_col = "#7bf5c7" if chg_v >= 0 else "#ffb3bc"
        chg_str = f"{chg_v:+.2f}%" if px_val > 0 else "—"

        vwap_val = float(w.get("vwap") or 0.0)
        rvol_val = float(w.get("rvol") or 0.0)
        atr_val = float(w.get("atr_pct") or 0.0)
        conv_val = float(w.get("conviction") or 0.0)
        s20_val = float(w.get("sma20") or 0.0)
        s50_val = float(w.get("sma50") or 0.0)
        rsi_val = float(w.get("rsi14") or 0.0)

        if is_short_term and (vwap_val > 0 or rvol_val > 0):
            tech_col = (
                f"VWAP ${vwap_val:,.2f}<div style='font-size:11px;opacity:.85'>RVOL {rvol_val:.2f}x</div>"
                if vwap_val > 0 else f"RVOL {rvol_val:.2f}x"
            )
            vol_col = f"RSI {rsi_val:.1f}<div style='font-size:11px;opacity:.85'>ATR {atr_val:.2f}%</div>" if px_val > 0 else "—"
        else:
            s20 = f"${s20_val:,.2f}" if s20_val > 0 else "—"
            s50 = f"${s50_val:,.2f}" if s50_val > 0 else "—"
            tech_col = f"{s20} / {s50}"
            vol_col = f"RSI {rsi_val:.1f}" if px_val > 0 else "—"

        mover_tag = (
            ' <span style="padding:1px 5px;border-radius:4px;background:#007a76;color:#fff;font-size:10px;font-weight:800">MOVER</span>'
            if w.get("is_mover") else ""
        )
        short_btn = (
            f"<button type='button' onclick=\"placeOrder('{sym}','short')\" style='padding:5px 9px;font-size:12px;background:#c9031e'>Short {order_btn_lbl}</button>"
            if rules.get("allow_short") else ""
        )
        wl_rows += (
            f"<tr>"
            f"<td><strong>{sym}</strong>{mover_tag}<div style='font-size:11px;opacity:.85'>{html.escape(str(w.get('label') or ''))}</div></td>"
            f"<td><strong>{px}</strong><div style='font-size:11px;color:{chg_col};font-weight:700'>{chg_str}</div></td>"
            f"<td>{tech_col}</td>"
            f"<td>{vol_col}</td>"
            f"<td><div style='display:flex;align-items:center;gap:6px;flex-wrap:wrap'>{_sig_badge(w.get('last_signal') or 'HOLD')}{_conviction_badge(conv_val)}"
            + (
                f"<span style='padding:1px 6px;border-radius:4px;background:{('#0c7c59' if int(w.get('intel_score') or 0) > 0 else '#c9031e')};color:#fff;font-size:10px;font-weight:800'>INTEL {int(w.get('intel_score') or 0):+d}</span>"
                if int(w.get("intel_score") or 0) != 0 else ""
            )
            + (
                f"<span style='padding:1px 6px;border-radius:4px;background:#b45309;color:#fff;font-size:10px;font-weight:800'>SQUEEZE {float(w.get('days_to_cover') or 0):.1f}d</span>"
                if float(w.get("days_to_cover") or 0) >= 3.0 else ""
            )
            + f"</div>"
            f"<div style='font-size:11px;opacity:.9;margin-top:3px'>{html.escape(str(w.get('signal_reason') or 'Click Scan Movers & Signals Now'))}</div>"
            + (
                f"<div style='font-size:11px;color:#93f5ee;margin-top:2px'>{html.escape(str(w.get('catalyst_summary') or ''))}</div>"
                if w.get("catalyst_summary") else ""
            )
            + f"</td>"
            f"<td><div style='display:flex;gap:5px;flex-wrap:wrap'>"
            f"<button type='button' onclick=\"placeOrder('{sym}','buy')\" style='padding:5px 9px;font-size:12px;background:#0c7c59'>Long {order_btn_lbl}</button>"
            f"{short_btn}"
            f"<button type='button' onclick=\"removeTicker('{sym}')\" style='padding:5px 8px;font-size:12px;background:#374151'>✕</button>"
            f"</div></td>"
            f"</tr>"
        )

    # Order audit rows
    ord_rows = ""
    for o in orders:
        o_side = str(o.get("side") or "").lower()
        if o_side in ("buy", "long"):
            side_col = "#0c7c59"
        elif o_side == "short":
            side_col = "#c9031e"
        else:
            side_col = "#b45309"
        ord_rows += (
            f"<tr>"
            f"<td style='font-size:12px'>{html.escape(str(o['created_at'])[5:16])}</td>"
            f"<td><span style='padding:2px 7px;border-radius:4px;background:{side_col};color:#fff;font-size:11px;font-weight:800'>{html.escape(o_side.upper())}</span></td>"
            f"<td><strong>{html.escape(str(o['symbol']))}</strong></td>"
            f"<td>${float(o['notional_usd']):,.2f} <span style='font-size:11px;opacity:.8'>@ ${float(o['fill_price']):,.2f}</span></td>"
            f"<td style='font-size:12px'>{html.escape(str(o['mode']).upper())} · {html.escape(str(o['status']))}</td>"
            f"<td style='font-size:12px'>{html.escape(str(o.get('reason') or ''))}</td>"
            f"</tr>"
        )
    if not ord_rows:
        ord_rows = "<tr><td colspan='6' class='muted'>No orders recorded yet. Every entry, exit, trailing stop, and guardrail block is logged here automatically.</td></tr>"

    # Recent runs
    run_rows = ""
    for r in runs:
        run_rows += (
            f"<tr>"
            f"<td style='font-size:12px'>{html.escape(str(r['started_at'])[5:16])}</td>"
            f"<td>{html.escape(str(r['kind']))} ({html.escape(str(r['mode']))})</td>"
            f"<td>{r['scanned_count']} scanned · {r['orders_count']} orders · {r['blocked_count']} guarded</td>"
            f"<td style='font-size:12px'><strong>{html.escape(str(r.get('outcome') or 'ok'))}</strong> · {html.escape(str(r.get('detail') or ''))}</td>"
            f"</tr>"
        )
    if not run_rows:
        run_rows = "<tr><td colspan='4' class='muted'>No automated runs recorded yet.</td></tr>"

    sweep_rows = ""
    for sw in sweeps:
        sweep_rows += (
            f"<tr>"
            f"<td style='font-size:12px'>{html.escape(str(sw['created_at'])[5:16])}</td>"
            f"<td><strong style='color:#7bf5c7'>${float(sw['swept_usd']):,.2f}</strong></td>"
            f"<td>${float(sw['equity_before']):,.2f} → keep ${float(sw['retained_base_usd']):,.2f}</td>"
            f"<td style='font-size:12px'>{html.escape(str(sw['mode']).upper())} · {html.escape(str(sw['status']))}</td>"
            f"<td style='font-size:12px'>{html.escape(str(sw.get('note') or ''))}</td>"
            f"</tr>"
        )
    if not sweep_rows:
        sweep_rows = "<tr><td colspan='5' class='muted'>No profit sweeps yet. When equity hits your $100+ target, positions auto-flatten and profits above $1 sweep here automatically.</td></tr>"


    # Build Live Cross-Asset Macro & SEC 8-K Intelligence Card
    m_regime = str(macro_state.get("regime") or "BALANCED")
    m_col = "#c9031e" if m_regime in ("HIGH_VOL_STRESS", "RISK_OFF") else ("#0c7c59" if m_regime == "RISK_ON" else "#007a76")
    macro_chips = ""
    for mkey in ("vix", "oil", "natgas", "gold", "tnx", "dxy", "btc"):
        ms = (macro_state.get("signals") or {}).get(mkey)
        if not ms:
            continue
        mc = float(ms.get("change_pct") or 0.0)
        mc_col = "#7bf5c7" if mc >= 0 else "#ffb3bc"
        macro_chips += (
            f"<div style='background:#091114;border:1px solid #00beb6;border-radius:8px;padding:7px 10px;min-width:120px'>"
            f"<div style='font-size:11px;opacity:.8'>{html.escape(str(ms.get('label') or mkey))}</div>"
            f"<div style='font-weight:900;font-size:15px'>{float(ms.get('price') or 0):,.2f} "
            f"<span style='font-size:12px;color:{mc_col}'>{mc:+.2f}%</span></div>"
            f"</div>"
        )
    if not macro_chips:
        macro_chips = "<div class='muted' style='font-size:13px'>Click <strong>Scan Movers &amp; Signals Now</strong> to fetch live ^VIX, Crude Oil, Natural Gas, Gold, 10Y Treasury Yield, DXY, Bitcoin, and SEC EDGAR Form 8-K filings.</div>"

    sec_rows = ""
    for ev in (macro_state.get("sec_recent") or [])[:8]:
        ev_sym = html.escape(str(ev.get("symbol") or ""))
        ev_sc = int(ev.get("score") or 0)
        sc_col = "#7bf5c7" if ev_sc > 0 else ("#ffb3bc" if ev_sc < 0 else "#cbd5e1")
        sec_rows += (
            f"<tr>"
            f"<td><strong>{ev_sym}</strong> <span style='font-size:11px;opacity:.8'>{html.escape(str(ev.get('company') or ''))}</span></td>"
            f"<td style='font-size:12px'>{html.escape(str(ev.get('file_date') or ''))}</td>"
            f"<td style='font-size:12px'>{html.escape(str(ev.get('summary') or ''))}</td>"
            f"<td style='color:{sc_col};font-weight:800'>{ev_sc:+d}</td>"
            f"<td><button type='button' onclick=\"quickAddWatch('{ev_sym}','SEC 8-K')\" style='padding:4px 8px;font-size:11px;background:#007a76'>+ Watch</button></td>"
            f"</tr>"
        )
    if not sec_rows:
        sec_rows = "<tr><td colspan='5' class='muted'>No SEC EDGAR 8-K filings loaded yet — click <strong>Scan Movers &amp; Signals Now</strong>.</td></tr>"

    ws_badge = (
        '<span style="padding:3px 9px;border-radius:6px;background:#0c7c59;color:#fff;font-weight:700;font-size:12px">Alpaca WebSocket v2 LIVE</span>'
        if ws_state.get("connected")
        else '<span style="padding:3px 9px;border-radius:6px;background:#1f3c42;color:#cfeef0;font-weight:700;font-size:12px">REST 3-Tier Fallback Active</span>'
    )
    if sprinter_sess:
        sp_locked = bool(sprinter_sess.get("locked"))
        sp_badge = (
            f'<span style="padding:3px 9px;border-radius:6px;background:#b45309;color:#fff;font-weight:800;font-size:12px">SPRINTER LOCKED: {html.escape(str(sprinter_sess.get("locked_reason") or "Session Closed"))}</span>'
            if sp_locked
            else f'<span style="padding:3px 9px;border-radius:6px;background:#0c7c59;color:#fff;font-weight:800;font-size:12px">SPRINTER SLEEVE ACTIVE · Start ${float(sprinter_sess.get("starting_equity") or 1.0):,.2f} · Realized ${float(sprinter_sess.get("realized_pl") or 0.0):+,.2f}</span>'
        )
    else:
        sp_badge = '<span style="padding:3px 9px;border-radius:6px;background:#263238;color:#dbe7ea;font-weight:600;font-size:12px">Standard Portfolio Mode (Enable Sprinter Mode in Settings for $1→$100 Isolated Sleeve)</span>'

    if premarket_leaders:
        pm_rows = "".join(
            f"<tr><td><strong>{html.escape(str(r.get('symbol') or ''))}</strong></td>"
            f"<td>${float(r.get('price') or 0.0):,.2f}</td>"
            f"<td>{float(r.get('change_pct') or 0.0):+.2f}%</td>"
            f"<td>{float(r.get('vol_accel') or 1.0):.2f}x</td>"
            f"<td>{float(r.get('spread_pct') or 0.0):.2f}%</td>"
            f"<td>{int(r.get('causal_bias') or 0):+d}</td>"
            f"<td style='font-size:12px'>{html.escape(str(r.get('catalyst_summary') or '')[:90])}</td></tr>"
            for r in premarket_leaders
        )
    else:
        pm_rows = '<tr><td colspan="7" class="muted">No pre-market catalyst scan cached today yet (auto-runs 08:00–09:29 ET or click Scan Pre-Market).</td></tr>'

    if causal_top:
        cg_rows = "".join(
            f"<tr><td><strong>{html.escape(str(c.get('symbol') or ''))}</strong></td>"
            f"<td style='font-weight:800;color:{'#7bf5c7' if int(c.get('causal_bias_score') or 0) >= 0 else '#ffb3bc'}'>{int(c.get('causal_bias_score') or 0):+d}</td>"
            f"<td style='font-size:12px'>{html.escape(str(c.get('demographic_y') or '')[:60])}</td>"
            f"<td style='font-size:12px'>{html.escape(str(c.get('top_rationale') or '')[:100])}</td></tr>"
            for c in causal_top
        )
    else:
        cg_rows = '<tr><td colspan="4" class="muted">No active Austrian causal edges yet. Click <strong>Refresh Causal Graph</strong> to map live macro, 8-K &amp; RSS events.</td></tr>'

    def _sel(cond: bool) -> str:
        return " selected" if cond else ""

    alpaca_hint = "Configured (leave blank to keep)" if (
        os.environ.get("ALPACA_API_KEY") or _load_saved_settings().get("ALPACA_API_KEY")
    ) else "Paste from app.alpaca.markets"

    day_pl = float(acct.get("day_pl") or 0.0)
    day_pl_col = "#7bf5c7" if day_pl >= 0 else "#ffb3bc"
    equity_val = float(acct.get("equity") or 0.0)
    cash_val = float(acct.get("cash") or 0.0)
    bp_val = float(acct.get("buying_power") or cash_val)

    sim_presets_html = ""
    if mode == "sim":
        sim_presets_html = (
            '<div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:8px">'
            '<span class="muted" style="font-size:12px;margin-right:4px">Simulator Bankroll Presets:</span>'
            '<button type="button" onclick="resetSim(1)" style="padding:6px 10px;font-size:12px;background:#c9031e">$1 Challenge</button>'
            '<button type="button" onclick="resetSim(100)" style="padding:6px 10px;font-size:12px;background:#007a76">$100</button>'
            '<button type="button" onclick="resetSim(1000)" style="padding:6px 10px;font-size:12px;background:#374151">$1,000</button>'
            '<button type="button" onclick="resetSim(25000)" style="padding:6px 10px;font-size:12px;background:#374151">$25,000</button>'
            '</div>'
        )

    sizing_summary = (
        f"{rules['position_size_pct']:.0f}% equity compounding (cap ${rules['max_order_usd']:,.0f}, next ~{_fmt_money(next_order_usd)})"
        if rules["sizing_mode"] == "pct_equity" else
        f"Fixed ${rules['max_order_usd']:,.2f}/trade"
    )
    trail_txt = f"Trailing -{rules['trailing_stop_pct']:.1f}%" if rules["trailing_stop_pct"] > 0 else "Trailing Off"
    strat_label = _STRATEGY_LABELS.get(rules["strategy"], rules["strategy"])
    tech_hdr = "VWAP / RVOL" if is_short_term else "SMA 20 / 50"
    vol_hdr = "RSI / ATR%" if is_short_term else "RSI 14"

    extra_css = """
    <style>
      .tr-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px}
      .tr-kpi{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin-top:12px}
      .tr-box{background:#000;border:2px solid #00beb6;border-radius:10px;padding:12px;color:#fff}
      .tr-box strong{display:block;font-size:21px;margin-top:4px;color:#fff}
      .tr-table{width:100%;border-collapse:collapse;margin-top:8px}
      .tr-table th,.tr-table td{padding:8px 10px;border-bottom:1px solid rgba(255,255,255,.15);text-align:left;vertical-align:top}
      .tr-table th{color:#00e5dc;font-size:12px;text-transform:uppercase;letter-spacing:.04em}
      .tr-grid label{display:flex;flex-direction:column;gap:4px;font-size:13px;font-weight:700}
      .tr-grid input,.tr-grid select{padding:8px;border-radius:6px;border:1px solid #00beb6;background:#091114;color:#fff}
    </style>
    """

    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>El Grande — Stock Trader</title>"
        + EL_GRANDE_CSS + extra_css + "</head><body>"
        + shell_open(
            active="trading",
            heading="Stock Trader — Short-Term 2-Way Scalper & Long-Term Engine",
            subtitle_html="Automated 5-min intraday LONG &amp; SHORT momentum/breakout/VWAP trading across live market movers, ADRs, and leveraged/inverse ETFs — plus long-term daily strategies.",
        )
        + f"""
{err_banner}
<div class="card">
  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
    <h2 style="margin:0">Autonomous Trading Control Deck</h2>
    <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
      {mkt_badge} {mode_badge} {horizon_badge} {auto_badge} {target_badge}
    </div>
  </div>
  <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
    <button type="button" onclick="toggleTrading(true)" style="background:#0c7c59">Turn Trading Autopilot ON</button>
    <button type="button" onclick="toggleTrading(false)" style="background:#c9031e">KILL SWITCH — Pause Trading</button>
    <button type="button" onclick="runTrAction('/api/trading/scan','Scanning live market movers, ADRs & 5-min intraday signals…')" style="background:#1f2937">Scan Movers &amp; Signals Now</button>
    <button type="button" onclick="runTrAction('/api/trading/tick','Running one 2-way strategy execution cycle…')" style="background:#007a76">Run Strategy Cycle Now</button>
    <button type="button" onclick="runTrAction('/api/trading/sweep','Flattening all positions &amp; sweeping profits above base to Vault…')" style="background:#b45309">Flatten &amp; Sweep Profits Now</button>
  </div>
  {sim_presets_html}
  <div id="tr-status" class="status-bar" style="margin-top:10px">
    Account: {html.escape(str(acct.get('account_label') or mode.upper()))} · Strategy: <strong>{html.escape(strat_label)}</strong> · Sizing: {html.escape(sizing_summary)} · Stops: SL -{rules['stop_loss_pct']:.1f}% / TP +{rules['take_profit_pct']:.1f}% / {html.escape(trail_txt)} · Poll: {rules['poll_seconds']}s · Daily Breaker: -{rules['daily_loss_limit_pct']:.1f}%.
  </div>
  <div class="tr-kpi">
    <div class="tr-box"><span style="font-size:12px;opacity:.85">Portfolio Equity</span><strong>{_fmt_money(equity_val)}</strong></div>
    <div class="tr-box"><span style="font-size:12px;opacity:.85">Cash / Buying Power</span><strong>{_fmt_money(cash_val)}</strong><span style="font-size:11px;opacity:.8">BP: {_fmt_money(bp_val)}</span></div>
    <div class="tr-box"><span style="font-size:12px;opacity:.85">Day P&amp;L</span><strong style="color:{day_pl_col}">${day_pl:+,.2f} ({float(acct.get('day_pl_pct') or 0):+.2f}%)</strong></div>
    <div class="tr-box"><span style="font-size:12px;opacity:.85">Open Positions</span><strong>{len(positions)} / {rules['max_positions']}</strong><span style="font-size:11px;opacity:.8">{long_cnt} Long · {short_cnt} Short</span></div>
    <div class="tr-box"><span style="font-size:12px;opacity:.85">Orders Today</span><strong>{orders_today} / {rules['max_daily_orders']}</strong><span style="font-size:11px;opacity:.8">Next size: {_fmt_money(next_order_usd)}</span></div>
    <div class="tr-box" style="border-color:#7bf5c7"><span style="font-size:12px;opacity:.85">Swept Profit Vault</span><strong style="color:#7bf5c7">{_fmt_money(vault_total)}</strong><span style="font-size:11px;opacity:.8">Target: {(_fmt_money(rules['daily_target_usd']) + ' auto-sweep') if rules['daily_target_usd'] > 0 else 'Disabled'}</span></div>
  </div>
</div>

<div class="card">
  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
    <h2 style="margin:0">Live Cross-Asset Price Signals &amp; SEC EDGAR 8-K Feed</h2>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <span style="padding:4px 10px;border-radius:6px;background:{m_col};color:#fff;font-weight:900;font-size:12px">REGIME: {html.escape(m_regime)}</span>
      <span class="muted" style="font-size:12px">Stop Volatility Multiplier: {float(macro_state.get('vol_stop_mult') or 1.0):.2f}x</span>
    </div>
  </div>
  <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">{macro_chips}</div>
  <div style="overflow-x:auto;margin-top:12px">
    <table class="tr-table">
      <thead><tr><th>SEC 8-K Ticker</th><th>Filed</th><th>Material Event Items</th><th>Impact</th><th>Track</th></tr></thead>
      <tbody>{sec_rows}</tbody>
    </table>
  </div>
</div>

<div class="card">
  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
    <div>
      <h2 style="margin:0">Intraday Sprinter ($1 → $100), WebSocket v2 &amp; Austrian Causal Graph</h2>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px">{sp_badge} {ws_badge}</div>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <button type="button" onclick="scanPremarket()" style="background:#006378">Scan Pre-Market Catalysts</button>
      <button type="button" onclick="refreshCausalGraph()" style="background:#007a76">Refresh Causal Graph</button>
    </div>
  </div>
  <div id="blueprint-msg" class="muted" style="margin-top:8px;font-size:12px"></div>
  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:14px;margin-top:12px">
    <div>
      <h3 style="margin:0 0 6px;font-size:14px">Pre-Market Catalyst Leaderboard (08:00–09:29 ET)</h3>
      <div style="overflow-x:auto">
        <table class="tr-table">
          <thead><tr><th>Ticker</th><th>Price</th><th>Chg%</th><th>VolAcc</th><th>Spread</th><th>Causal</th><th>Catalyst</th></tr></thead>
          <tbody>{pm_rows}</tbody>
        </table>
      </div>
    </div>
    <div>
      <h3 style="margin:0 0 6px;font-size:14px">Austrian Causal Graph (Event X → Demographic Y → Ticker Z)</h3>
      <div style="overflow-x:auto">
        <table class="tr-table">
          <thead><tr><th>Ticker Z</th><th>Bias</th><th>Demographic Group Y</th><th>Mengerian Mechanism</th></tr></thead>
          <tbody>{cg_rows}</tbody>
        </table>
      </div>
    </div>
  </div>
</div>

<div class="card">
  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
    <div>
      <h2 style="margin:0">Real-Data Historical Backtester (1-Min &amp; 5-Min Exchange Bars)</h2>
      <p class="muted" style="margin:4px 0 0">Replays your active strategy chronologically on the last 5 trading days of real 5-minute market bars with slippage, stops, compounding &amp; $100 sweep.</p>
    </div>
    <div style="display:flex;gap:8px;align-items:center">
      <select id="bt-interval" style="padding:7px 10px;border-radius:6px;background:#091114;color:#fff;border:1px solid #1f3c42">
        <option value="1m" selected>1-Min Bars (Sprinter / Velocity)</option>
        <option value="5m">5-Min Bars (Intraday)</option>
      </select>
      <button type="button" onclick="runBacktest()" style="background:#007a76">Run Real-Data Backtest Now</button>
    </div>
  </div>
  <div id="bt-output" class="muted" style="margin-top:10px;font-size:13px">Click <strong>Run Real-Data Backtest Now</strong> to verify empirical win rate, profit factor, drawdown &amp; trades on live exchange history.</div>
</div>

<div class="card">
  <h2>Open Positions (Long &amp; Short · Mandatory Trade Thesis)</h2>
  <div style="overflow-x:auto">
    <table class="tr-table">
      <thead><tr><th>Ticker</th><th>Side</th><th>Shares</th><th>Entry → Last</th><th>Market Value</th><th>Unrealized P&amp;L</th><th>Active Thesis &amp; Target / Stop</th><th>Action</th></tr></thead>
      <tbody>{pos_rows}</tbody>
    </table>
  </div>
</div>

<div class="card">
  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
    <h2 style="margin:0">Closed-Trade Edge &amp; Self-Tuning Feedback Loop</h2>
    <div style="display:flex;gap:10px;flex-wrap:wrap;font-size:13px">
      <span><strong>{perf_summary['total_trades']}</strong> Closed</span>
      <span>Win Rate: <strong style="color:#7bf5c7">{perf_summary['win_rate_pct']:.1f}%</strong></span>
      <span>Avg R: <strong style="color:#93f5ee">{perf_summary['avg_r']:+.2f}R</strong></span>
      <span>Realized P&amp;L: <strong style="color:{('#7bf5c7' if perf_summary['total_pnl_usd'] >= 0 else '#ffb3bc')}">${perf_summary['total_pnl_usd']:+,.2f}</strong></span>
      <span>Avg Hold: <strong>{perf_summary['avg_hold_minutes']:.0f}m</strong></span>
    </div>
  </div>
  <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">{bucket_chips}</div>
  <div style="overflow-x:auto;margin-top:10px">
    <table class="tr-table">
      <thead><tr><th>Closed</th><th>Ticker</th><th>Entry → Exit</th><th>P&amp;L / R-Mult</th><th>Hold / Session</th><th>Exit Reason &amp; Entry Thesis</th></tr></thead>
      <tbody>{closed_rows}</tbody>
    </table>
  </div>
</div>

<div class="card">
  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
    <h2 style="margin:0">Live Market Movers &amp; Watchlist Signals</h2>
    <form onsubmit="addTicker(event)" style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
      <input name="symbol" placeholder="Ticker (e.g. NVDA, SQQQ)" required style="width:165px;padding:7px">
      <input name="label" placeholder="Note (optional)" style="width:155px;padding:7px">
      <button type="submit" style="padding:7px 12px;background:#0c7c59">+ Add Ticker</button>
    </form>
  </div>
  <div style="overflow-x:auto">
    <table class="tr-table">
      <thead><tr><th>Ticker</th><th>Price / 1D</th><th>{tech_hdr}</th><th>{vol_hdr}</th><th>Signal &amp; Conviction (-100..+100)</th><th>Quick Trade</th></tr></thead>
      <tbody>{wl_rows}</tbody>
    </table>
  </div>
</div>

<div class="card">
  <h2>Strategy, Market Screener, Compounding &amp; Risk Controls</h2>
  <p class="muted">Short-term strategies scan live US &amp; international ADR movers plus 2×/3× leveraged/inverse ETFs on 5-minute intraday bars and trade BOTH Long &amp; Short with automatic trailing stops and % equity compounding. Switch to any Long-Term Daily strategy at any time.</p>
  <form onsubmit="saveTradingSettings(event)">
    <div class="tr-grid">
      <label>Execution Mode
        <select name="mode">
          <option value="sim"{_sel(mode == 'sim')}>Built-In Simulator ($1 Challenge / $100 / $25k — Zero API Key)</option>
          <option value="paper"{_sel(mode == 'paper')}>Alpaca Paper Trading (Free Practice)</option>
          <option value="live"{_sel(mode == 'live')}>Alpaca LIVE Money (Real Brokerage)</option>
        </select>
      </label>
      <label>Strategy Engine
        <select name="strategy">
          <optgroup label="High-Velocity Short-Duration Sequential (1-Min / 5-Min)">
            <option value="hayek_velocity_1m"{_sel(rules['strategy'] == 'hayek_velocity_1m')}>Hayekian 1-Min High-Velocity Sequential (Long-Only Small-Cap Bursts)</option>
            <option value="hayek_price_discovery"{_sel(rules['strategy'] == 'hayek_price_discovery')}>Hayekian Price-Discovery (5-Min Relative Dispersion + Order-Flow + Efficiency)</option>
            <option value="intraday_scalp_both"{_sel(rules['strategy'] == 'intraday_scalp_both')}>2-Way Intraday Scalp (VWAP + EMA 9/21 + MACD + RVOL)</option>
            <option value="orb_breakout"{_sel(rules['strategy'] == 'orb_breakout')}>Opening Range Breakout (ORB 15m + RVOL + VWAP)</option>
            <option value="vwap_reversion"{_sel(rules['strategy'] == 'vwap_reversion')}>VWAP Stretch Snapback (±1.8σ + RSI 7)</option>
          </optgroup>
          <optgroup label="Long-Term Strategies (Daily Bars)">
            <option value="momentum_sma"{_sel(rules['strategy'] == 'momentum_sma')}>Trend Momentum (SMA 20/50 + RSI 14)</option>
            <option value="mean_reversion_rsi"{_sel(rules['strategy'] == 'mean_reversion_rsi')}>Oversold Bounce (RSI &lt;= 36 in Uptrend)</option>
            <option value="dividend_dca"{_sel(rules['strategy'] == 'dividend_dca')}>Holding Cash-Sweep DCA (Steady Index/Dividend)</option>
          </optgroup>
        </select>
      </label>
      <label>Trade Direction (Short-Duration Long vs Short-Selling)
        <select name="allow_short">
          <option value="0"{_sel(not bool(rules['allow_short']))}>Long-Only Rapid Bursts (Default — Zero Short-Selling)</option>
          <option value="1"{_sel(bool(rules['allow_short']))}>2-Way (Allow Short-Selling Too)</option>
        </select>
      </label>
      <label>Small-Cap Fast-Mover Priority
        <select name="small_cap_focus">
          <option value="1"{_sel(bool(rules['small_cap_focus']))}>Enabled — Prioritize Sub-$50 Small-Cap Gainers &amp; Bursts</option>
          <option value="0"{_sel(not bool(rules['small_cap_focus']))}>All Market Caps Equally</option>
        </select>
      </label>
      <label>Listed Penny Stocks ($0.50–$5 Option)
        <select name="include_penny_stocks">
          <option value="1"{_sel(bool(rules['include_penny_stocks']))}>Included as Equal Option (Auto Whole-Share Qty Fallback)</option>
          <option value="0"{_sel(not bool(rules['include_penny_stocks']))}>Excluded ($5+ Stocks Only)</option>
        </select>
      </label>
      <label>Intraday Bar Resolution
        <select name="bar_interval">
          <option value="1m"{_sel(rules['bar_interval'] == '1m')}>1-Minute Bars (High-Velocity Sequential)</option>
          <option value="5m"{_sel(rules['bar_interval'] == '5m')}>5-Minute Bars (Intraday Swing)</option>
        </select>
      </label>
      <label>Live Market-Wide Mover Screener
        <select name="discover_movers">
          <option value="1"{_sel(bool(rules['discover_movers']))}>Enabled — Auto-Scan Gainers, Losers, Actives &amp; ADRs</option>
          <option value="0"{_sel(not bool(rules['discover_movers']))}>Watchlist Only (Manual Symbols)</option>
        </select>
      </label>
      <label>Live SEC 8-K, News, Short Interest &amp; Macro Data
        <select name="use_live_intel">
          <option value="1"{_sel(bool(rules['use_live_intel']))}>Enabled — Fuse SEC 8-K, News, Short Interest &amp; VIX/Oil/10Y</option>
          <option value="0"{_sel(not bool(rules['use_live_intel']))}>Price &amp; Volume Tape Only</option>
        </select>
      </label>
      <label>2×/3× Leveraged &amp; Inverse ETFs
        <select name="include_leveraged">
          <option value="1"{_sel(bool(rules['include_leveraged']))}>Included (TQQQ, SQQQ, SOXL, SOXS, TNA, TZA, GUSH, DRIP…)</option>
          <option value="0"{_sel(not bool(rules['include_leveraged']))}>Off (Regular Equities/ADRs Only)</option>
        </select>
      </label>
      <label>Position Sizing Mode
        <select name="sizing_mode">
          <option value="pct_equity"{_sel(rules['sizing_mode'] == 'pct_equity')}>% of Equity Compounding ($1 → $100)</option>
          <option value="fixed_usd"{_sel(rules['sizing_mode'] == 'fixed_usd')}>Fixed Dollar Size ($ USD)</option>
        </select>
      </label>
      <label>Position Size (% of Equity)
        <input name="position_size_pct" value="{rules['position_size_pct']:.1f}">
      </label>
      <label>Max Single Order Cap ($ USD)
        <input name="max_order_usd" value="{rules['max_order_usd']:.2f}">
      </label>
      <label>Protected Cash Reserve Floor ($ USD)
        <input name="min_cash_reserve_usd" value="{rules['min_cash_reserve_usd']:.2f}">
      </label>
      <label>Max Open Positions
        <input name="max_positions" value="{rules['max_positions']}">
      </label>
      <label>Max Daily Orders
        <input name="max_daily_orders" value="{rules['max_daily_orders']}">
      </label>
      <label>Auto Stop-Loss (%)
        <input name="stop_loss_pct" value="{rules['stop_loss_pct']:.1f}">
      </label>
      <label>Auto Take-Profit (%)
        <input name="take_profit_pct" value="{rules['take_profit_pct']:.1f}">
      </label>
      <label>Per-Trade Dollar Harvest ($ · 0=Use % TP/Trail)
        <input name="per_trade_profit_usd" value="{rules['per_trade_profit_usd']:.2f}">
      </label>
      <label>Auto Trailing Stop-Loss (% · 0=Off)
        <input name="trailing_stop_pct" value="{rules['trailing_stop_pct']:.1f}">
      </label>
      <label>Daily Loss Circuit Breaker (%)
        <input name="daily_loss_limit_pct" value="{rules['daily_loss_limit_pct']:.1f}">
      </label>
      <label>Intraday Poll Interval (Seconds)
        <input name="poll_seconds" value="{rules['poll_seconds']}">
      </label>
      <label>Flatten Before Market Close (3:50 PM ET)
        <select name="flatten_eod">
          <option value="1"{_sel(bool(rules['flatten_eod']))}>Yes — Go Flat Before Close (No Overnight Gap Risk)</option>
          <option value="0"{_sel(not bool(rules['flatten_eod']))}>No — Allow Holding Positions Overnight</option>
        </select>
      </label>
      <label>PDT 3-Day-Trade Guard (&lt;$25k Margin)
        <select name="pdt_guard">
          <option value="0"{_sel(not bool(rules['pdt_guard']))}>Off (Cash Account / Simulator / Unrestricted)</option>
          <option value="1"{_sel(bool(rules['pdt_guard']))}>On (Pause After 3 Day Trades in 5 Days under $25k)</option>
        </select>
      </label>
      <label>Daily Profit Target / Auto-Withdraw ($ · 0=Off)
        <input name="daily_target_usd" value="{rules['daily_target_usd']:.2f}">
      </label>
      <label>Base Bankroll Retained After Sweep ($ USD)
        <input name="target_reset_base_usd" value="{rules['target_reset_base_usd']:.2f}">
      </label>
      <label>When $100 Target Hit
        <select name="target_action">
          <option value="flatten_withdraw_stop"{_sel(rules['target_action'] == 'flatten_withdraw_stop')}>Flatten All, Pull 100% Out &amp; STOP Autopilot Until Re-Funded</option>
          <option value="flatten_sweep_pause"{_sel(rules['target_action'] == 'flatten_sweep_pause')}>Flatten All, Sweep Above Base &amp; Pause Today</option>
          <option value="flatten_sweep_continue"{_sel(rules['target_action'] == 'flatten_sweep_continue')}>Flatten All, Sweep Above Base &amp; Keep Trading Base</option>
        </select>
      </label>
      <label>Min Reward-to-Risk Ratio (Thesis Gate)
        <input name="min_rr_ratio" value="{rules['min_rr_ratio']:.2f}">
      </label>
      <label>Max Live Bid-Ask Spread (% · Liquidity Filter)
        <input name="max_spread_pct" value="{rules['max_spread_pct']:.2f}">
      </label>
      <label>Stagnant Trade Time-Stop (Minutes · 0=Off)
        <input name="time_stop_minutes" value="{rules['time_stop_minutes']}">
      </label>
      <label>Active Capital Rotation (Divest Stalled → Stronger Mover)
        <select name="rotate_enabled">
          <option value="1"{_sel(bool(rules['rotate_enabled']))}>Enabled — Rotate Stalled Positions into 80+ Conv Movers</option>
          <option value="0"{_sel(not bool(rules['rotate_enabled']))}>Off — Hold Until Stop/Target/Time-Stop</option>
        </select>
      </label>
      <label>Exchange-Native Bracket Orders (Alpaca Whole Shares)
        <select name="use_bracket_orders">
          <option value="1"{_sel(bool(rules['use_bracket_orders']))}>Enabled — Attach Server-Side Take-Profit &amp; Stop-Loss</option>
          <option value="0"{_sel(not bool(rules['use_bracket_orders']))}>Simple Market Orders Only</option>
        </select>
      </label>
      <label>Settled-Cash Guard (Cash Accounts · Avoid GFV)
        <select name="respect_settled_cash">
          <option value="1"{_sel(bool(rules['respect_settled_cash']))}>Enabled — Trade Settled Cash Only on Cash Accounts</option>
          <option value="0"{_sel(not bool(rules['respect_settled_cash']))}>Use Full Reported Buying Power</option>
        </select>
      </label>
      <label>Isolated Single-Day Sprinter Mode ($1 → $100 Sleeve)
        <select name="sprinter_mode">
          <option value="1"{_sel(bool(rules.get('sprinter_mode')))}>Enabled — Isolate Intraday Sprinter From Long-Term Holdings</option>
          <option value="0"{_sel(not bool(rules.get('sprinter_mode')))}>Off — Standard Whole-Account Mode</option>
        </select>
      </label>
      <label>Sprinter Starting Sleeve Capital ($ USD · $1.00 Floor Override)
        <input name="sprinter_start_usd" value="{float(rules.get('sprinter_start_usd') or 1.0):.2f}">
      </label>
      <label>Alpaca WebSocket v2 Live Streaming (Sub-Second Quotes)
        <select name="use_websocket">
          <option value="1"{_sel(bool(rules.get('use_websocket', True)))}>Enabled — WebSocket v2 Stream + 3-Tier REST Fallback</option>
          <option value="0"{_sel(not bool(rules.get('use_websocket', True)))}>REST Polling Only</option>
        </select>
      </label>
      <label>Pre-Market Catalyst Scanner (08:00–09:29 ET Cross-Sector)
        <select name="premarket_scan_enabled">
          <option value="1"{_sel(bool(rules.get('premarket_scan_enabled', True)))}>Enabled — Cache Top 20 Pre-Open Movers</option>
          <option value="0"{_sel(not bool(rules.get('premarket_scan_enabled', True)))}>Off</option>
        </select>
      </label>
      <label>Austrian Causal Graph Engine (Event X → Group Y → Ticker Z)
        <select name="use_causal_graph">
          <option value="1"{_sel(bool(rules.get('use_causal_graph', True)))}>Enabled — Tape-Confirmed Bounded Modifier (±25 Conviction)</option>
          <option value="0"{_sel(not bool(rules.get('use_causal_graph', True)))}>Off</option>
        </select>
      </label>
      <label>Alpaca API Key ID
        <input name="alpaca_api_key" type="password" autocomplete="off" placeholder="{html.escape(alpaca_hint)}">
      </label>
      <label>Alpaca API Secret Key
        <input name="alpaca_api_secret" type="password" autocomplete="off" placeholder="{html.escape(alpaca_hint)}">
      </label>
    </div>
    <div style="margin-top:12px;display:flex;gap:10px;align-items:center;flex-wrap:wrap">
      <button type="submit" style="background:#0c7c59">Save Trading Settings</button>
      <button type="button" onclick="applyHighVelocityPreset()" style="background:#007a76">Apply High-Velocity $1 → $100 Small-Cap Preset</button>
      <span id="tr-save-msg" class="muted"></span>
    </div>
  </form>
</div>

<div class="card">
  <h2>Profit-Sweep Vault Ledger ($1 → $100 Withdrawals)</h2>
  <div style="overflow-x:auto">
    <table class="tr-table">
      <thead><tr><th>Time</th><th>Swept Profit</th><th>Before → Retained Base</th><th>Mode / Status</th><th>Details</th></tr></thead>
      <tbody>{sweep_rows}</tbody>
    </table>
  </div>
</div>

<div class="card">
  <h2>Order Audit Ledger</h2>
  <div style="overflow-x:auto">
    <table class="tr-table">
      <thead><tr><th>Time</th><th>Side</th><th>Ticker</th><th>Amount / Price</th><th>Mode / Status</th><th>Rule / Reason</th></tr></thead>
      <tbody>{ord_rows}</tbody>
    </table>
  </div>
</div>

<div class="card">
  <h2>Recent Automated Runs</h2>
  <div style="overflow-x:auto">
    <table class="tr-table">
      <thead><tr><th>Time</th><th>Job</th><th>Counts</th><th>Outcome</th></tr></thead>
      <tbody>{run_rows}</tbody>
    </table>
  </div>
</div>

<script>
async function toggleTrading(enable) {{
  const st = document.getElementById('tr-status');
  const badge = document.getElementById('tr-badge');
  st.textContent = enable ? 'Enabling Stock Trading Autopilot & fast intraday loop…' : 'Activating KILL SWITCH — pausing Stock Trader…';
  try {{
    const r = await fetch('/api/trading/autopilot', {{
      method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{enabled: !!enable}})
    }});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Could not toggle trading autopilot.');
    badge.textContent = d.enabled ? 'TRADING AUTOPILOT ON' : 'TRADING PAUSED';
    badge.style.background = d.enabled ? '#0c7c59' : '#c9031e';
    st.textContent = d.message || 'Updated.';
  }} catch (e) {{ st.textContent = 'Error: ' + e.message; }}
}}
async function runTrAction(url, label) {{
  const st = document.getElementById('tr-status');
  st.textContent = label;
  try {{
    const r = await fetch(url, {{method: 'POST'}});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Action failed.');
    st.textContent = d.message || 'Done — refreshing…';
    setTimeout(() => location.reload(), 800);
  }} catch (e) {{ st.textContent = 'Error: ' + e.message; }}
}}
async function placeOrder(symbol, side) {{
  const st = document.getElementById('tr-status');
  st.textContent = 'Submitting ' + side.toUpperCase() + ' order for ' + symbol + '…';
  try {{
    const r = await fetch('/api/trading/order', {{
      method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{symbol, side}})
    }});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Order blocked.');
    st.textContent = d.message || 'Order submitted — refreshing…';
    setTimeout(() => location.reload(), 700);
  }} catch (e) {{ st.textContent = 'Blocked / Error: ' + e.message; }}
}}
async function addTicker(ev) {{
  ev.preventDefault();
  const payload = Object.fromEntries(new FormData(ev.target).entries());
  const r = await fetch('/api/trading/watchlist', {{
    method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify(payload)
  }});
  if (r.ok) location.reload();
}}
async function removeTicker(symbol) {{
  const r = await fetch('/api/trading/watchlist/' + encodeURIComponent(symbol) + '/delete', {{method: 'POST'}});
  if (r.ok) location.reload();
}}
async function saveTradingSettings(ev) {{
  ev.preventDefault();
  const msg = document.getElementById('tr-save-msg');
  msg.textContent = 'Saving trading rules & guardrails…';
  const payload = Object.fromEntries(new FormData(ev.target).entries());
  try {{
    const r = await fetch('/api/trading/settings', {{
      method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify(payload)
    }});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Save failed.');
    msg.textContent = d.message || 'Saved!';
    setTimeout(() => location.reload(), 650);
  }} catch (e) {{ msg.textContent = 'Error: ' + e.message; }}
}}
async function resetSim(amount) {{
  const st = document.getElementById('tr-status');
  const amt = Number(amount) || 100;
  st.textContent = 'Resetting simulator bankroll to $' + amt.toLocaleString() + '…';
  const r = await fetch('/api/trading/sim/reset', {{
    method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{amount: amt}})
  }});
  if (r.ok) location.reload();
}}
async function quickAddWatch(symbol, label) {{
  const r = await fetch('/api/trading/watchlist', {{
    method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{symbol, label}})
  }});
  if (r.ok) location.reload();
}}
async function scanPremarket() {{
  const msg = document.getElementById('blueprint-msg');
  msg.textContent = 'Scanning cross-sector pre-market catalysts (SEC 8-K, volume acceleration, spreads & Austrian causal bias)…';
  try {{
    const r = await fetch('/api/trading/premarket/scan', {{ method: 'POST' }});
    const d = await r.json();
    if (!r.ok || !d.ok) throw new Error(d.error || 'Pre-market scan failed');
    msg.textContent = 'Cached ' + (d.count || 0) + ' pre-market catalyst leaders. Refreshing…';
    setTimeout(() => location.reload(), 600);
  }} catch (e) {{
    msg.textContent = 'Pre-market scan error: ' + e.message;
  }}
}}
async function refreshCausalGraph() {{
  const msg = document.getElementById('blueprint-msg');
  msg.textContent = 'Ingesting macro tape, SEC 8-K & RSS news into Austrian Causal Graph (Event X → Group Y → Ticker Z)…';
  try {{
    const r = await fetch('/api/trading/causal/refresh', {{ method: 'POST' }});
    const d = await r.json();
    if (!r.ok || !d.ok) throw new Error(d.error || 'Causal refresh failed');
    msg.textContent = 'Mapped ' + (d.events_ingested || 0) + ' causal events & ' + (d.edges_created || 0) + ' company exposures. Refreshing…';
    setTimeout(() => location.reload(), 600);
  }} catch (e) {{
    msg.textContent = 'Causal graph error: ' + e.message;
  }}
}}
async function runBacktest() {{
  const box = document.getElementById('bt-output');
  const ivEl = document.getElementById('bt-interval');
  const barIv = ivEl ? ivEl.value : '1m';
  box.textContent = 'Fetching real ' + barIv + ' historical exchange bars & replaying strategy… (takes ~5 seconds)';
  try {{
    const r = await fetch('/api/trading/backtest', {{
      method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{bar_interval: barIv}})
    }});
    const d = await r.json();
    if (!r.ok || !d.ok) throw new Error(d.error || 'Backtest failed.');
    let htmlStr = '<div style="padding:10px;border-radius:8px;background:#091114;border:1px solid #00beb6;color:#fff">'
      + '<strong>' + d.message + '</strong>'
      + '<div style="font-size:12px;opacity:.85;margin-top:4px">Symbols: ' + (d.symbols_tested || []).join(', ') + ' · Timeframe: ' + d.timeframe + '</div>';
    if (d.recent_trades && d.recent_trades.length) {{
      htmlStr += '<table class="tr-table" style="margin-top:8px"><thead><tr><th>Symbol</th><th>Side</th><th>Entry → Exit</th><th>P&amp;L</th><th>Exit Reason</th></tr></thead><tbody>';
      for (const tr of d.recent_trades) {{
        const col = tr.pnl_usd >= 0 ? '#7bf5c7' : '#ffb3bc';
        htmlStr += '<tr><td><strong>' + tr.symbol + '</strong></td><td>' + tr.side + '</td><td>$' + tr.entry + ' → $' + tr.exit + '</td><td style="color:' + col + ';font-weight:800">$' + (tr.pnl_usd >= 0 ? '+' : '') + tr.pnl_usd.toFixed(2) + ' (' + (tr.pnl_pct >= 0 ? '+' : '') + tr.pnl_pct.toFixed(2) + '%)</td><td style="font-size:12px">' + tr.reason + '</td></tr>';
      }}
      htmlStr += '</tbody></table>';
    }}
    htmlStr += '</div>';
    box.innerHTML = htmlStr;
  }} catch (e) {{
    box.textContent = 'Backtest error: ' + e.message;
  }}
}}
async function applyHighVelocityPreset() {{
  const msg = document.getElementById('tr-save-msg');
  msg.textContent = 'Applying High-Velocity 1-Min Long-Only Small-Cap Sequential preset…';
  try {{
    const r = await fetch('/api/trading/settings', {{
      method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{
        mode: 'sim',
        strategy: 'hayek_velocity_1m',
        allow_short: '0',
        small_cap_focus: '1',
        include_penny_stocks: '1',
        bar_interval: '1m',
        discover_movers: '1',
        use_live_intel: '1',
        include_leveraged: '0',
        sizing_mode: 'pct_equity',
        position_size_pct: '99',
        max_order_usd: '500',
        min_cash_reserve_usd: '0',
        max_positions: '1',
        max_daily_orders: '500',
        stop_loss_pct: '1.2',
        take_profit_pct: '2.5',
        trailing_stop_pct: '0.6',
        per_trade_profit_usd: '0',
        daily_loss_limit_pct: '10.0',
        flatten_eod: '1',
        pdt_guard: '0',
        poll_seconds: '15',
        daily_target_usd: '100',
        target_reset_base_usd: '0',
        target_action: 'flatten_withdraw_stop',
        min_rr_ratio: '1.6',
        max_spread_pct: '0.60',
        time_stop_minutes: '6',
        rotate_enabled: '1',
        use_bracket_orders: '1',
        sprinter_mode: '1',
        sprinter_start_usd: '1.00',
        use_websocket: '1',
        premarket_scan_enabled: '1',
        use_causal_graph: '1',
        respect_settled_cash: '1'
      }})
    }});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Preset failed.');
    msg.textContent = d.message || 'Preset applied!';
    setTimeout(() => location.reload(), 650);
  }} catch (e) {{ msg.textContent = 'Error: ' + e.message; }}
}}
</script>
"""
        + shell_close()
        + "</body></html>"
    )


@bp.route("/trading")
def trading_page():
    return Response(_render_trading_page(), mimetype="text/html")


@bp.route("/api/trading/summary")
def trading_summary_api():
    _sync_trading_env()
    conn = trading_store.connect()
    try:
        snap = engine.companion_snapshot(conn)
        rules = engine.active_rules()
    finally:
        conn.close()
    return jsonify({"ok": True, "summary": snap, "rules": rules})


@bp.route("/api/trading/autopilot", methods=["POST"])
def trading_toggle_autopilot():
    _sync_trading_env()
    data = request.get_json(silent=True) or {}
    want_on = bool(data.get("enabled"))
    _save_desk_settings({"TRADING_AUTOPILOT_ENABLED": "1" if want_on else "0"})
    if want_on:
        _ensure_linux_timer_enabled()
        engine.start_fast_trader_thread()
    rules = engine.active_rules()
    mode = broker.active_mode().upper()
    msg = (
        f"Stock Trading Autopilot ENABLED ({mode} mode · {rules['strategy']} · polling every {rules['poll_seconds']}s during US market hours)."
        if want_on else
        "KILL SWITCH activated — Stock Trading Autopilot is PAUSED."
    )
    return jsonify({"ok": True, "enabled": want_on, "mode": mode, "message": msg})


@bp.route("/api/trading/scan", methods=["POST"])
def trading_scan_api():
    _sync_trading_env()
    conn = trading_store.connect()
    try:
        res = engine.scan_watchlist(conn)
    finally:
        conn.close()
    movers_note = f" ({res.get('movers_discovered', 0)} live movers discovered)" if res.get("movers_discovered") else ""
    return jsonify({
        "ok": True,
        **res,
        "message": (
            f"Scanned {res['scanned']} symbol(s){movers_note}: "
            f"{res['buys']} BUY LONG, {res.get('shorts', 0)} SHORT, {res['sells']} EXIT."
        ),
    })


@bp.route("/api/trading/tick", methods=["POST"])
def trading_tick_api():
    _sync_trading_env()
    conn = trading_store.connect()
    try:
        res = engine.run_tick(conn, force=True)
    finally:
        conn.close()
    if res.get("target_hit"):
        msg = (res.get("sweep") or {}).get("message") or "Daily target hit — positions flattened & profits swept!"
    elif res.get("target_locked"):
        msg = "Daily profit target already hit & swept today — staying flat so winnings are locked."
    elif res.get("market_open", True):
        msg = (
            f"Cycle complete ({res.get('mode', 'sim').upper()} · {res.get('strategy', '')}): "
            f"{res.get('orders', 0)} order(s) placed, {res.get('blocked', 0)} guarded."
        )
    else:
        msg = "US equity market is currently closed — live quotes & signals refreshed, zero orders placed."
    return jsonify({"ok": True, **res, "message": msg})


@bp.route("/api/trading/sweep", methods=["POST"])
def trading_sweep_api():
    _sync_trading_env()
    conn = trading_store.connect()
    try:
        res = engine.execute_profit_sweep(conn, manual=True)
    finally:
        conn.close()
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.route("/api/trading/backtest", methods=["POST"])
def trading_backtest_api():
    _sync_trading_env()
    data = request.get_json(silent=True) or {}
    syms = data.get("symbols") if isinstance(data.get("symbols"), list) else None
    strat = str(data.get("strategy") or "").strip() or None
    try:
        start_cash = float(data.get("starting_cash") or 100.0)
    except (ValueError, TypeError):
        start_cash = 100.0
    bar_iv = str(data.get("bar_interval") or "").strip().lower() or None
    conn = trading_store.connect()
    try:
        res = backtester.run_real_data_backtest(
            conn, symbols=syms, strategy=strat, starting_cash=max(1.0, start_cash), bar_interval=bar_iv
        )
    finally:
        conn.close()
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.route("/api/trading/premarket/scan", methods=["POST"])
def trading_premarket_scan_api():
    _sync_trading_env()
    rules = engine.active_rules()
    conn = trading_store.connect()
    try:
        res = screener.scan_premarket_catalysts(
            conn,
            include_penny_stocks=rules["include_penny_stocks"],
            max_spread_pct=rules["max_spread_pct"],
            limit=20,
        )
    finally:
        conn.close()
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.route("/api/trading/causal", methods=["GET"])
def trading_causal_api():
    _sync_trading_env()
    conn = trading_store.connect()
    try:
        top = trading_store.list_top_causal_biases(conn, limit=25)
        events = trading_store.list_active_causal_events(conn, limit=25)
    finally:
        conn.close()
    return jsonify({"ok": True, "biases": top, "events": events})


@bp.route("/api/trading/causal/refresh", methods=["POST"])
def trading_causal_refresh_api():
    _sync_trading_env()
    conn = trading_store.connect()
    try:
        res = intelligence.refresh_causal_graph(conn)
        top = trading_store.list_top_causal_biases(conn, limit=20)
    finally:
        conn.close()
    return jsonify({"ok": True, **res, "biases": top})


@bp.route("/api/trading/intel")
def trading_intel_api():
    _sync_trading_env()
    conn = trading_store.connect()
    try:
        macro = trading_store.load_macro_state(conn)
    finally:
        conn.close()
    return jsonify({"ok": True, "macro": macro})


@bp.route("/api/trading/performance")
def trading_performance_api():
    _sync_trading_env()
    mode = engine.active_rules()["mode"]
    conn = trading_store.connect()
    try:
        summary = trading_store.performance_summary(conn, mode=mode)
        trades = trading_store.list_closed_trades(conn, mode=mode, limit=40)
    finally:
        conn.close()
    return jsonify({"ok": True, "mode": mode, "summary": summary, "closed_trades": trades})


@bp.route("/api/trading/order", methods=["POST"])
def trading_manual_order_api():
    _sync_trading_env()
    data = request.get_json(silent=True) or {}
    sym = str(data.get("symbol") or "").strip()
    side = str(data.get("side") or "").strip().lower()
    notional = None
    if data.get("notional_usd") not in (None, ""):
        try:
            notional = float(str(data.get("notional_usd")))
        except ValueError:
            return jsonify({"ok": False, "error": "Invalid order dollar amount"}), 400
    conn = trading_store.connect()
    try:
        res = engine.execute_manual_order(conn, sym, side, notional_usd=notional)
    finally:
        conn.close()
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.route("/api/trading/watchlist", methods=["GET", "POST"])
def trading_watchlist_api():
    _sync_trading_env()
    conn = trading_store.connect()
    try:
        if request.method == "POST":
            data = request.get_json(silent=True) or {}
            sym = trading_store.upsert_watchlist_symbol(conn, str(data.get("symbol") or ""), str(data.get("label") or ""))
            return jsonify({"ok": True, "symbol": sym})
        return jsonify({"ok": True, "watchlist": trading_store.list_watchlist(conn)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    finally:
        conn.close()


@bp.route("/api/trading/watchlist/<symbol>/delete", methods=["POST"])
def trading_watchlist_delete_api(symbol: str):
    conn = trading_store.connect()
    try:
        trading_store.remove_watchlist_symbol(conn, symbol)
    finally:
        conn.close()
    return jsonify({"ok": True})


@bp.route("/api/trading/settings", methods=["POST"])
def trading_save_settings_api():
    data = request.get_json(silent=True) or {}
    mode = str(data.get("mode") or "sim").strip().lower()
    if mode not in ("sim", "paper", "live"):
        mode = "sim"
    strategy = str(data.get("strategy") or "hayek_velocity_1m").strip().lower()
    if strategy not in engine.ALL_STRATEGIES:
        strategy = "hayek_velocity_1m"
    sizing_mode = str(data.get("sizing_mode") or "pct_equity").strip().lower()
    if sizing_mode not in ("pct_equity", "fixed_usd"):
        sizing_mode = "pct_equity"
    target_action = str(data.get("target_action") or "flatten_withdraw_stop").strip().lower()
    if target_action not in ("flatten_withdraw_stop", "flatten_sweep_pause", "flatten_sweep_continue"):
        target_action = "flatten_withdraw_stop"
    bar_iv = str(data.get("bar_interval") or ("1m" if strategy == "hayek_velocity_1m" else "5m")).strip().lower()
    if bar_iv not in ("1m", "5m"):
        bar_iv = "1m" if strategy == "hayek_velocity_1m" else "5m"

    updates = {
        "TRADING_MODE": mode,
        "TRADING_STRATEGY": strategy,
        "TRADING_ALLOW_SHORT": _safe_bool_str(data.get("allow_short"), False),
        "TRADING_SMALL_CAP_FOCUS": _safe_bool_str(data.get("small_cap_focus"), True),
        "TRADING_INCLUDE_PENNY_STOCKS": _safe_bool_str(data.get("include_penny_stocks"), True),
        "TRADING_BAR_INTERVAL": bar_iv,
        "TRADING_DISCOVER_MOVERS": _safe_bool_str(data.get("discover_movers"), True),
        "TRADING_INCLUDE_LEVERAGED": _safe_bool_str(data.get("include_leveraged"), False),
        "TRADING_SIZING_MODE": sizing_mode,
        "TRADING_POSITION_SIZE_PCT": _safe_float(data.get("position_size_pct"), 99.0, 1.0, 100.0),
        "TRADING_MAX_ORDER_USD": _safe_float(data.get("max_order_usd"), 500.0, 1.0, 100000.0),
        "TRADING_MIN_CASH_RESERVE_USD": _safe_float(data.get("min_cash_reserve_usd"), 0.0, 0.0, 1_000_000.0),
        "TRADING_MAX_POSITIONS": _safe_int(data.get("max_positions"), 1, 1, 30),
        "TRADING_MAX_DAILY_ORDERS": _safe_int(data.get("max_daily_orders"), 500, 1, 2000),
        "TRADING_DAILY_LOSS_LIMIT_PCT": _safe_float(data.get("daily_loss_limit_pct"), 10.0, 0.5, 50.0),
        "TRADING_STOP_LOSS_PCT": _safe_float(data.get("stop_loss_pct"), 1.2, 0.3, 40.0),
        "TRADING_TAKE_PROFIT_PCT": _safe_float(data.get("take_profit_pct"), 2.5, 0.3, 200.0),
        "TRADING_TRAILING_STOP_PCT": _safe_float(data.get("trailing_stop_pct"), 0.6, 0.0, 25.0),
        "TRADING_PER_TRADE_PROFIT_USD": _safe_float(data.get("per_trade_profit_usd"), 0.0, 0.0, 10000.0),
        "TRADING_FLATTEN_EOD": _safe_bool_str(data.get("flatten_eod"), True),
        "TRADING_PDT_GUARD": _safe_bool_str(data.get("pdt_guard"), False),
        "TRADING_POLL_SECONDS": _safe_int(data.get("poll_seconds"), 15, 5, 900),
        "TRADING_DAILY_TARGET_USD": _safe_float(data.get("daily_target_usd"), 100.0, 0.0, 10_000_000.0),
        "TRADING_TARGET_RESET_BASE_USD": _safe_float(data.get("target_reset_base_usd"), 0.0, 0.0, 100_000.0),
        "TRADING_TARGET_ACTION": target_action,
        "TRADING_USE_LIVE_INTEL": _safe_bool_str(data.get("use_live_intel"), True),
        "TRADING_MIN_RR_RATIO": _safe_float(data.get("min_rr_ratio"), 1.6, 0.5, 10.0),
        "TRADING_MAX_SPREAD_PCT": _safe_float(data.get("max_spread_pct"), 0.60, 0.05, 5.0),
        "TRADING_TIME_STOP_MINUTES": _safe_int(data.get("time_stop_minutes"), 6, 0, 240),
        "TRADING_ROTATE_ENABLED": _safe_bool_str(data.get("rotate_enabled"), True),
        "TRADING_USE_BRACKET_ORDERS": _safe_bool_str(data.get("use_bracket_orders"), True),
        "TRADING_RESPECT_SETTLED_CASH": _safe_bool_str(data.get("respect_settled_cash"), True),
        "TRADING_SPRINTER_MODE": _safe_bool_str(data.get("sprinter_mode"), False),
        "TRADING_SPRINTER_START_USD": _safe_float(data.get("sprinter_start_usd"), 1.0, 1.0, 100_000.0),
        "TRADING_USE_WEBSOCKET": _safe_bool_str(data.get("use_websocket"), True),
        "TRADING_PREMARKET_SCAN": _safe_bool_str(data.get("premarket_scan_enabled"), True),
        "TRADING_USE_CAUSAL_GRAPH": _safe_bool_str(data.get("use_causal_graph"), True),
    }

    for env_key, field in (("ALPACA_API_KEY", "alpaca_api_key"), ("ALPACA_API_SECRET", "alpaca_api_secret")):
        val = str(data.get(field) or "").strip()
        if val:
            for ch in ("\r", "\n", "'", '"', "\\", "%"):
                val = val.replace(ch, "")
            updates[env_key] = val

    try:
        _save_desk_settings(updates)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "message": f"Saved trading rules ({mode.upper()} · {strategy} · {sizing_mode})."})


@bp.route("/api/trading/sim/reset", methods=["POST"])
def trading_sim_reset_api():
    data = request.get_json(silent=True) or {}
    try:
        amt = float(str(data.get("amount", 100.0)).strip())
    except (ValueError, TypeError):
        amt = 100.0
    amt = max(1.0, min(1_000_000.0, amt))
    conn = trading_store.connect()
    try:
        trading_store.sim_reset(conn, amt)
    finally:
        conn.close()
    return jsonify({"ok": True, "amount": amt, "message": f"Simulator reset to ${amt:,.2f} cash."})
