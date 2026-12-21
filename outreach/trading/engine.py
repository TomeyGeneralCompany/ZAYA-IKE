"""High-Velocity 2-Way (LONG & SHORT) Short-Term + Long-Term Stock Trading Engine.

Supports:
  - Short-Term Intraday Strategies (5-min bars, VWAP/ORB/EMA/MACD/RVOL/RSI7):
      * intraday_scalp_both (2-way LONG & SHORT momentum scalp — default)
      * orb_breakout        (2-way Opening Range Breakout + volume surge)
      * vwap_reversion      (2-way extreme VWAP 1.8σ snapback)
  - Long-Term Swing/Hold Strategies (daily bars):
      * momentum_sma, mean_reversion_rsi, dividend_dca
  - Market-Wide Live Mover Screener (US equities, global ADRs, 2x/3x bull & inverse ETFs).
  - Dynamic % Equity Compounding (down to $1.00 fractional shares for $1 -> $100 runs) OR Fixed $.
  - Dynamic Trailing Stop-Loss, Hard Stop-Loss, Take-Profit, EOD Flat, Daily Loss Breaker & Legal PDT Guard.
"""

from __future__ import annotations

from datetime import datetime
import os
import threading
import time
from typing import Any

import httpx

from config import SMTP
from core.logbook import get_logger
from sequencer import mailer
from trading import broker, intelligence, market_data, screener, store as trading_store, thesis

log = get_logger(__name__)

ALL_STRATEGIES = (
    "hayek_velocity_1m",
    "hayek_price_discovery",
    "intraday_scalp_both",
    "orb_breakout",
    "vwap_reversion",
    "momentum_sma",
    "mean_reversion_rsi",
    "dividend_dca",
)

_fast_thread_started = False
_fast_thread_lock = threading.Lock()
_tick_exec_lock = threading.Lock()


def _cfg_float(key: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(str(os.environ.get(key, str(default)) or str(default)).strip())
    except (ValueError, TypeError):
        v = default
    return max(lo, min(hi, v))


def _cfg_int(key: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(float(str(os.environ.get(key, str(default)) or str(default)).strip()))
    except (ValueError, TypeError):
        v = default
    return max(lo, min(hi, v))


def _cfg_bool(key: str, default: bool) -> bool:
    raw = os.environ.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def active_rules() -> dict[str, Any]:
    strategy = os.environ.get("TRADING_STRATEGY", "hayek_velocity_1m").strip().lower()
    if strategy not in ALL_STRATEGIES:
        strategy = "hayek_velocity_1m"
    sizing_mode = os.environ.get("TRADING_SIZING_MODE", "pct_equity").strip().lower()
    if sizing_mode not in ("pct_equity", "fixed_usd"):
        sizing_mode = "pct_equity"
    target_action = os.environ.get("TRADING_TARGET_ACTION", "flatten_withdraw_stop").strip().lower()
    if target_action not in ("flatten_withdraw_stop", "flatten_sweep_pause", "flatten_sweep_continue"):
        target_action = "flatten_withdraw_stop"
    bar_raw = os.environ.get("TRADING_BAR_INTERVAL", "").strip().lower()
    if bar_raw in ("1m", "5m"):
        bar_interval = bar_raw
    else:
        bar_interval = "1m" if strategy == "hayek_velocity_1m" else "5m"
    return {
        "mode": broker.active_mode(),
        "enabled": _cfg_bool("TRADING_AUTOPILOT_ENABLED", False),
        "strategy": strategy,
        "is_short_term": strategy in market_data.SHORT_TERM_STRATEGIES,
        "bar_interval": bar_interval,
        "allow_short": _cfg_bool("TRADING_ALLOW_SHORT", False),
        "small_cap_focus": _cfg_bool("TRADING_SMALL_CAP_FOCUS", True),
        "include_penny_stocks": _cfg_bool("TRADING_INCLUDE_PENNY_STOCKS", True),
        "discover_movers": _cfg_bool("TRADING_DISCOVER_MOVERS", True),
        "use_live_intel": _cfg_bool("TRADING_USE_LIVE_INTEL", True),
        "include_leveraged": _cfg_bool("TRADING_INCLUDE_LEVERAGED", False),
        "sizing_mode": sizing_mode,
        "position_size_pct": _cfg_float("TRADING_POSITION_SIZE_PCT", 99.0, 1.0, 100.0),
        "max_order_usd": _cfg_float("TRADING_MAX_ORDER_USD", 500.0, 1.0, 100000.0),
        "max_positions": _cfg_int("TRADING_MAX_POSITIONS", 1, 1, 30),
        "max_daily_orders": _cfg_int("TRADING_MAX_DAILY_ORDERS", 500, 1, 2000),
        "min_cash_reserve_usd": _cfg_float("TRADING_MIN_CASH_RESERVE_USD", 0.0, 0.0, 1_000_000.0),
        "daily_loss_limit_pct": _cfg_float("TRADING_DAILY_LOSS_LIMIT_PCT", 10.0, 0.5, 50.0),
        "stop_loss_pct": _cfg_float("TRADING_STOP_LOSS_PCT", 1.2, 0.3, 40.0),
        "take_profit_pct": _cfg_float("TRADING_TAKE_PROFIT_PCT", 2.5, 0.3, 200.0),
        "trailing_stop_pct": _cfg_float("TRADING_TRAILING_STOP_PCT", 0.6, 0.0, 25.0),
        "per_trade_profit_usd": _cfg_float("TRADING_PER_TRADE_PROFIT_USD", 0.0, 0.0, 10000.0),
        "flatten_eod": _cfg_bool("TRADING_FLATTEN_EOD", True),
        "pdt_guard": _cfg_bool("TRADING_PDT_GUARD", False),
        "poll_seconds": _cfg_int("TRADING_POLL_SECONDS", 15, 5, 900),
        "daily_target_usd": _cfg_float("TRADING_DAILY_TARGET_USD", 100.0, 0.0, 10_000_000.0),
        "target_reset_base_usd": _cfg_float("TRADING_TARGET_RESET_BASE_USD", 0.0, 0.0, 100_000.0),
        "target_action": target_action,
        "min_rr_ratio": _cfg_float("TRADING_MIN_RR_RATIO", 1.6, 0.5, 10.0),
        "max_spread_pct": _cfg_float("TRADING_MAX_SPREAD_PCT", 0.60, 0.05, 5.0),
        "time_stop_minutes": _cfg_int("TRADING_TIME_STOP_MINUTES", 6, 0, 240),
        "rotate_enabled": _cfg_bool("TRADING_ROTATE_ENABLED", True),
        "use_bracket_orders": _cfg_bool("TRADING_USE_BRACKET_ORDERS", True),
        "respect_settled_cash": _cfg_bool("TRADING_RESPECT_SETTLED_CASH", True),
        # Blueprint Phases 1-3: Isolated Sprinter, WebSocket v2, Pre-Market & Austrian Causal Graph
        "sprinter_mode": _cfg_bool("TRADING_SPRINTER_MODE", False),
        "sprinter_start_usd": _cfg_float("TRADING_SPRINTER_START_USD", 1.0, 1.0, 100_000.0),
        "use_websocket": _cfg_bool("TRADING_USE_WEBSOCKET", True),
        "premarket_scan_enabled": _cfg_bool("TRADING_PREMARKET_SCAN", True),
        "use_causal_graph": _cfg_bool("TRADING_USE_CAUSAL_GRAPH", True),
    }


def _sprinter_sleeve_equity(
    sprinter_session: dict[str, Any] | None,
    sprinter_positions: list[dict[str, Any]] | None = None,
) -> float:
    """Compute isolated single-day sprinter sleeve equity (starting + realized + active unrealized)."""
    if not sprinter_session:
        return 0.0
    base = float(sprinter_session.get("starting_equity") or 0.0)
    realized = float(sprinter_session.get("realized_pl") or 0.0)
    unreal = sum(float(p.get("unrealized_pl") or 0.0) for p in (sprinter_positions or []))
    return round(max(0.0, base + realized + unreal), 4)


def compute_order_notional(
    account: dict[str, Any],
    rules: dict[str, Any],
    *,
    sprinter_session: dict[str, Any] | None = None,
) -> float:
    """Calculate next trade dollar size with Blueprint $1.00 notional floor override & sprinter isolation."""
    cash_pool = float(account.get("cash") or 0.0)
    if (
        rules.get("respect_settled_cash", True)
        and str(account.get("account_type") or "").lower() == "cash"
        and account.get("settled_cash") is not None
    ):
        cash_pool = min(cash_pool, float(account.get("settled_cash") or 0.0))
    avail_cash = max(0.0, cash_pool - rules["min_cash_reserve_usd"])
    bp = min(avail_cash, float(account.get("buying_power") or avail_cash))
    if bp < 1.0:
        return 0.0

    # Isolate intraday sprinter capital from any long-term portfolio balance
    if rules.get("sprinter_mode") and sprinter_session is not None:
        sleeve_cash = max(
            0.0,
            float(sprinter_session.get("starting_equity") or 0.0)
            + float(sprinter_session.get("realized_pl") or 0.0),
        )
        bp = min(bp, sleeve_cash)
        eq = sleeve_cash
    else:
        eq = max(float(account.get("equity") or 0.0), bp)

    if bp < 1.0:
        return 0.0

    if rules["sizing_mode"] == "pct_equity":
        return broker.clamp_micro_notional(
            eq,
            bp,
            pct_equity=float(rules.get("position_size_pct") or 99.0),
            min_notional_usd=1.0,
            max_order_usd=float(rules.get("max_order_usd") or 500.0),
        )
    notional = min(float(rules["max_order_usd"]), bp)
    return round(notional, 2) if notional >= 1.0 else 0.0


def _notify_owner(subject: str, body: str, *, urgent: bool = False) -> bool:
    alert_email = (
        os.environ.get("ACQ_ALERT_EMAIL", "").strip()
        or os.environ.get("ABD_OWNER_REPORT_TO", "").strip()
        or os.environ.get("SMTP_EMAIL", "").strip()
        or SMTP.get("email", "").strip()
    )
    push_url = os.environ.get("ACQ_PUSH_URL", "").strip()
    smtp_user = os.environ.get("SMTP_EMAIL", "").strip() or SMTP.get("email", "").strip()
    smtp_pass = os.environ.get("SMTP_APP_PASSWORD", "").strip() or SMTP.get("password", "").strip()
    sent = False
    if alert_email and smtp_user and smtp_pass:
        try:
            res = mailer.send_email(alert_email, subject, body, dry_run=False)
            sent = res.status == "sent"
        except Exception as exc:
            log.debug("Trading owner email alert skipped: %s", exc)
    if push_url.startswith(("http://", "https://")):
        try:
            httpx.post(
                push_url,
                content=body[:400].encode("utf-8"),
                headers={"Title": subject[:80], "Priority": "urgent" if urgent else "default"},
                timeout=8.0,
            )
            sent = True
        except Exception as exc:
            log.debug("Trading push alert skipped: %s", exc)
    return sent


def check_entry_guardrails(
    conn,
    *,
    symbol: str,
    side: str,
    notional_usd: float,
    account: dict[str, Any],
    positions: list[dict[str, Any]],
    rules: dict[str, Any],
    manual: bool = False,
) -> tuple[bool, str]:
    """Verify configured risk & legal rules BEFORE any LONG or SHORT entry executes."""
    if not account.get("connected"):
        return False, str(account.get("error") or "Brokerage account not connected.")
    if side == "short" and not rules["allow_short"] and not manual:
        return False, "Blocked: Short selling is disabled in Trading Settings."
    if notional_usd < 1.0:
        return False, "Order amount must be at least $1.00."
    if notional_usd > rules["max_order_usd"] + 0.01:
        return False, f"Blocked: ${notional_usd:,.2f} exceeds Max Position Order cap (${rules['max_order_usd']:,.2f})."
    # Daily loss circuit breaker
    if float(account.get("day_pl_pct") or 0.0) <= -abs(rules["daily_loss_limit_pct"]):
        return False, f"Circuit Breaker: Intraday P&L ({account['day_pl_pct']:.2f}%) hit -{rules['daily_loss_limit_pct']:.1f}% daily loss limit."
    # Optional cash reserve floor
    cash_after = float(account.get("cash") or 0.0) - notional_usd
    if cash_after < rules["min_cash_reserve_usd"] - 0.01:
        return False, (
            f"Blocked: Cash after trade (${cash_after:,.2f}) would breach Cash Reserve Floor "
            f"(${rules['min_cash_reserve_usd']:,.2f})."
        )
    if notional_usd > float(account.get("buying_power") or 0.0) + 0.01:
        return False, f"Blocked: Insufficient buying power (${account.get('buying_power', 0):,.2f})."
    # Optional FINRA PDT guard on Alpaca margin accounts < $25k
    if (
        rules["pdt_guard"]
        and rules["mode"] in ("paper", "live")
        and float(account.get("equity") or 0.0) < 25000.0
        and int(account.get("daytrade_count") or 0) >= 3
    ):
        return False, "PDT Guard: Account under $25k has 3 rolling day trades. Pause or switch to Cash Account."
    held_symbols = {p["symbol"] for p in positions}
    if not manual:
        if symbol not in held_symbols and len(positions) >= rules["max_positions"]:
            return False, f"Blocked: Max Open Positions limit reached ({len(positions)}/{rules['max_positions']})."
        if trading_store.orders_today_count(conn, mode=rules["mode"]) >= rules["max_daily_orders"]:
            return False, f"Blocked: Daily order cap reached ({rules['max_daily_orders']}/day)."
    return True, "OK"


# Backward-compatible alias for existing tests/callers
def check_buy_guardrails(
    conn,
    *,
    symbol: str,
    notional_usd: float,
    account: dict[str, Any],
    positions: list[dict[str, Any]],
    rules: dict[str, Any],
    manual: bool = False,
) -> tuple[bool, str]:
    return check_entry_guardrails(
        conn, symbol=symbol, side="long", notional_usd=notional_usd,
        account=account, positions=positions, rules=rules, manual=manual,
    )


def scan_watchlist(
    conn,
    *,
    strategy: str | None = None,
    discover_movers: bool | None = None,
) -> dict[str, Any]:
    """Scan live market-wide movers + pinned watchlist on 5m intraday (short-term) or daily (long-term) bars."""
    started = datetime.now().isoformat(timespec="seconds")
    rules = active_rules()
    strat = strategy or rules["strategy"]
    use_intraday = strat in market_data.SHORT_TERM_STRATEGIES
    do_discover = rules["discover_movers"] if discover_movers is None else discover_movers

    scanned = 0
    buys = 0
    shorts = 0
    sells = 0
    errors = 0
    movers_added = 0
    results: list[dict[str, Any]] = []

    with httpx.Client(timeout=12.0) as client:
        # 1. Live Market-Wide Mover Discovery (gainers, losers, global ADRs, small caps, 2x/3x ETFs)
        if do_discover:
            movers = screener.discover_market_movers(
                limit=24,
                include_leveraged=rules["include_leveraged"],
                long_only=not rules["allow_short"],
                small_cap_focus=rules["small_cap_focus"],
                include_penny_stocks=rules["include_penny_stocks"],
                client=client,
            )
            open_syms = {p["symbol"] for p in broker.list_positions(conn, mode=rules["mode"])}
            fresh_syms = {m["symbol"] for m in movers} | open_syms
            trading_store.clear_stale_movers(conn, keep_symbols=fresh_syms)
            for m in movers:
                trading_store.upsert_watchlist_symbol(conn, m["symbol"], m["label"], is_mover=True)
                movers_added += 1

        # Pull live Cross-Asset Macro Regime & SEC EDGAR 8-K Material Events once per scan
        macro_data: dict[str, Any] = {}
        sec_by_sym: dict[str, dict[str, Any]] = {}
        sec_recent: list[dict[str, Any]] = []
        if rules["use_live_intel"]:
            try:
                macro_data = intelligence.fetch_macro_regime(client=client)
                sec_pack = intelligence.fetch_recent_sec_8k(client=client)
                sec_by_sym = sec_pack.get("by_symbol") or {}
                sec_recent = sec_pack.get("recent") or []
                trading_store.save_macro_state(conn, macro_data, sec_recent)
                if do_discover:
                    injected = 0
                    for ev in sec_recent:
                        if abs(int(ev.get("score") or 0)) >= 12 and injected < 4:
                            trading_store.upsert_watchlist_symbol(
                                conn, ev["symbol"], f"SEC 8-K: {ev['summary'][:45]}", is_mover=True
                            )
                            movers_added += 1
                            injected += 1
                if rules.get("use_causal_graph"):
                    try:
                        intelligence.refresh_causal_graph(
                            conn, macro=macro_data, sec_8k=sec_by_sym, headlines=[], client=client
                        )
                    except Exception:
                        pass
            except Exception as exc:
                log.debug("Live macro/SEC intelligence skipped: %s", exc)

        # Inject cached 08:00-09:29 ET pre-market catalyst leaders so 09:30 ET targets live leaders immediately
        if do_discover and rules.get("premarket_scan_enabled"):
            try:
                for pm in trading_store.load_premarket_cache(conn, limit=6):
                    trading_store.upsert_watchlist_symbol(
                        conn,
                        pm["symbol"],
                        pm.get("label") or f"Pre-Market Catalyst ({pm['symbol']})",
                        is_mover=True,
                    )
                    movers_added += 1
            except Exception:
                pass

        bench_short, bench_sess = 0.0, 0.0
        cached_spy: tuple[list[dict[str, float]], str] | None = None
        bar_iv = "1m" if strat == "hayek_velocity_1m" else rules["bar_interval"]
        if strat in ("hayek_velocity_1m", "hayek_price_discovery"):
            spy_bars, spy_src = market_data.fetch_intraday_bars("SPY", interval=bar_iv, client=client)
            if spy_bars:
                bench_short, bench_sess = market_data.benchmark_returns(spy_bars)
                cached_spy = (spy_bars, spy_src)

        watchlist = trading_store.list_watchlist(conn, active_only=True)
        for item in watchlist:
            sym = item["symbol"]
            intel: dict[str, Any] = {}
            if rules["use_live_intel"]:
                try:
                    intel = intelligence.gather_ticker_intelligence(
                        sym, macro=macro_data, sec_by_symbol=sec_by_sym, client=client
                    )
                except Exception as exc:
                    log.debug("Ticker intelligence skipped for %s: %s", sym, exc)

            if use_intraday:
                if sym == "SPY" and cached_spy is not None:
                    bars, source = cached_spy
                else:
                    bars, source = market_data.fetch_intraday_bars(sym, interval=bar_iv, client=client)
                if not bars:
                    errors += 1
                    continue
                sig = market_data.evaluate_intraday_signal(
                    bars,
                    strategy=strat,
                    allow_short=rules["allow_short"],
                    bench_ret_short=bench_short if sym != "SPY" else 0.0,
                    bench_ret_session=bench_sess if sym != "SPY" else 0.0,
                    intel_score=int(intel.get("intel_score") or 0),
                    squeeze_fuel=bool(intel.get("squeeze_fuel")),
                )
            else:
                closes, source = market_data.fetch_daily_closes(sym, client=client)
                if not closes:
                    errors += 1
                    continue
                sig = market_data.evaluate_signal(closes, strategy=strat)

            trading_store.update_watchlist_quote(
                conn,
                sym,
                last_price=sig["last_price"],
                change_pct=sig["change_pct"],
                sma20=sig["sma20"],
                sma50=sig["sma50"],
                vwap=sig.get("vwap", 0.0),
                rvol=sig.get("rvol", 1.0),
                atr_pct=sig.get("atr_pct", 0.0),
                rsi14=sig["rsi14"],
                conviction=sig.get("conviction", 0),
                intel_score=int(intel.get("intel_score") or 0),
                catalyst_summary=str(intel.get("summary") or ""),
                days_to_cover=float(intel.get("days_to_cover") or 0.0),
                sector=str(intel.get("sector") or ""),
                signal=sig["signal"],
                reason=f"[{source}] {sig['reason']}",
            )
            scanned += 1
            if sig["signal"] == "BUY":
                buys += 1
            elif sig["signal"] == "SHORT":
                shorts += 1
            elif sig["signal"] == "SELL":
                sells += 1
            results.append({"symbol": sym, "source": source, **sig})

    trading_store.record_run(
        conn,
        kind="scan",
        mode=rules["mode"],
        scanned_count=scanned,
        outcome="ok" if scanned > 0 or not watchlist else "partial",
        detail=f"{scanned} scanned ({movers_added} live movers): {buys} LONG, {shorts} SHORT, {sells} EXIT",
        started_at=started,
        ended_at=datetime.now().isoformat(timespec="seconds"),
    )
    return {
        "scanned": scanned,
        "movers_discovered": movers_added,
        "buys": buys,
        "shorts": shorts,
        "sells": sells,
        "errors": errors,
        "items": results,
    }


def _hold_minutes(opened_at: str) -> float:
    """Compute elapsed hold time in minutes from an ISO timestamp."""
    if not opened_at:
        return 0.0
    try:
        dt = datetime.fromisoformat(str(opened_at).replace("Z", "+00:00"))
        now = datetime.now(dt.tzinfo) if dt.tzinfo else datetime.now()
        return max(0.0, (now - dt).total_seconds() / 60.0)
    except Exception:
        return 0.0


def _record_close_and_feedback(
    conn,
    *,
    symbol: str,
    side: str,
    entry_price: float,
    exit_price: float,
    qty: float,
    notional_usd: float,
    realized_pl: float | None,
    exit_reason: str,
    info: dict[str, Any],
    rules: dict[str, Any],
    strategy_override: str | None = None,
    opened_at_fallback: str = "",
) -> None:
    """Persist order audit row + closed-trade feedback metrics, then clear open peak/context."""
    sym = trading_store.clean_symbol(symbol)
    ctx = trading_store.get_position_context(conn, sym)
    s = "short" if str(side or ctx.get("side") or "long").lower() == "short" else "long"
    ep = float(entry_price or ctx.get("entry_price") or 0.0)
    xp = float(info.get("fill_price") or exit_price or ep)
    q = float(info.get("qty") or qty or 0.0)
    if realized_pl is not None:
        pnl_usd = float(realized_pl)
    elif info.get("realized_pl") is not None:
        pnl_usd = float(info["realized_pl"])
    elif ep > 0 and q > 0:
        pnl_usd = (ep - xp) * q if s == "short" else (xp - ep) * q
    else:
        pnl_usd = 0.0
    cost = ep * q if ep > 0 and q > 0 else 0.0
    if cost > 0:
        pnl_pct = (pnl_usd / cost) * 100.0
    elif ep > 0:
        pnl_pct = (((ep - xp) / ep) if s == "short" else ((xp - ep) / ep)) * 100.0
    else:
        pnl_pct = 0.0

    stop_px = float(ctx.get("stop_price") or 0.0)
    if ep > 0 and stop_px > 0 and abs(ep - stop_px) / ep >= 0.002:
        risk_pct = (abs(ep - stop_px) / ep) * 100.0
    else:
        risk_pct = max(0.5, abs(float(rules.get("stop_loss_pct") or 2.5)))
    r_mult = round(pnl_pct / max(0.25, risk_pct), 2)
    hold_m = _hold_minutes(str(ctx.get("opened_at") or opened_at_fallback or ""))

    trading_store.record_closed_trade(
        conn,
        mode=rules["mode"],
        symbol=sym,
        side=s,
        setup_tag=str(ctx.get("setup_tag") or strategy_override or rules["strategy"]),
        sector=str(ctx.get("sector") or ""),
        session_bucket=str(ctx.get("session_bucket") or thesis.current_session_bucket()),
        entry_price=ep,
        exit_price=xp,
        qty=q,
        pnl_usd=pnl_usd,
        pnl_pct=pnl_pct,
        r_multiple=r_mult,
        hold_minutes=hold_m,
        exit_reason=exit_reason,
        thesis_text=str(ctx.get("thesis_text") or ""),
    )
    if rules.get("sprinter_mode"):
        trading_store.record_sprinter_realized_pl(conn, mode=rules["mode"], delta_usd=pnl_usd)
        trading_store.unregister_sprinter_symbol(conn, mode=rules["mode"], symbol=sym)
    trading_store.clear_position_peak(conn, sym)
    trading_store.record_order(
        conn,
        symbol=sym,
        side="close",
        mode=rules["mode"],
        strategy=strategy_override or rules["strategy"],
        notional_usd=info.get("notional_usd", notional_usd),
        qty=q,
        fill_price=xp,
        status=info.get("status", "filled"),
        broker_order_id=info.get("broker_order_id", ""),
        reason=exit_reason,
    )


def execute_manual_order(conn, symbol: str, side: str, *, notional_usd: float | None = None) -> dict[str, Any]:
    """Execute one explicit user-triggered BUY (Long), SHORT, or SELL/CLOSE order."""
    rules = active_rules()
    sym = trading_store.clean_symbol(symbol)
    if not sym:
        return {"ok": False, "error": "Invalid ticker symbol"}
    side_clean = str(side or "").strip().lower()
    if side_clean not in ("buy", "short", "sell", "close"):
        return {"ok": False, "error": "Side must be 'buy', 'short', or 'sell' (close)"}

    wl_map = {w["symbol"]: w for w in trading_store.list_watchlist(conn)}
    ref_price = float((wl_map.get(sym) or {}).get("last_price") or 0.0)
    if ref_price <= 0:
        bars, _ = market_data.fetch_intraday_bars(sym)
        if bars:
            ref_price = float(bars[-1]["c"])
    if side_clean in ("buy", "short") and ref_price <= 0:
        return {"ok": False, "error": f"Could not fetch a live price for {sym}."}

    account = broker.get_account(conn, mode=rules["mode"])
    positions = broker.list_positions(conn, mode=rules["mode"])

    if side_clean in ("buy", "short"):
        amt = float(notional_usd) if notional_usd is not None else compute_order_notional(account, rules)
        if amt < 1.0:
            amt = min(rules["max_order_usd"], float(account.get("buying_power") or 0.0))
        entry_side = "short" if side_clean == "short" else "long"
        ok_guard, reason = check_entry_guardrails(
            conn, symbol=sym, side=entry_side, notional_usd=amt,
            account=account, positions=positions, rules=rules, manual=True,
        )
        if not ok_guard:
            trading_store.record_order(
                conn, symbol=sym, side=side_clean, mode=rules["mode"], strategy="manual",
                notional_usd=amt, qty=0.0, fill_price=ref_price, status="blocked", reason=reason,
            )
            return {"ok": False, "error": reason}
        if entry_side == "short":
            ok_ord, info = broker.submit_short_entry(conn, sym, amt, ref_price=ref_price, mode=rules["mode"])
        else:
            ok_ord, info = broker.submit_notional_buy(conn, sym, amt, ref_price=ref_price, mode=rules["mode"])
        if not ok_ord:
            return {"ok": False, "error": info.get("error", "Order rejected")}
        trading_store.update_position_peak(conn, sym, entry_side, info["fill_price"])
        trading_store.save_position_context(
            conn, sym, side=entry_side, entry_price=info["fill_price"],
            setup_tag="manual", session_bucket=thesis.current_session_bucket(),
            thesis_text=f"Manual {entry_side.upper()} {sym} @ ${info['fill_price']:,.2f}",
        )
        trading_store.record_order(
            conn, symbol=sym, side=side_clean, mode=rules["mode"], strategy="manual",
            notional_usd=info["notional_usd"], qty=info["qty"], fill_price=info["fill_price"],
            status=info["status"], broker_order_id=info.get("broker_order_id", ""),
            reason=f"Manual {entry_side.upper()} entry from El Grande Stock Trader",
        )
        return {
            "ok": True,
            "order": info,
            "message": f"{entry_side.upper()} {sym} (${info['notional_usd']:,.2f} @ ${info['fill_price']:,.2f}) submitted in {rules['mode'].upper()} mode.",
        }

    # CLOSE / SELL full position (works for both LONG and SHORT)
    existing_pos = next((p for p in positions if p["symbol"] == sym), {})
    ok_cls, info = broker.close_position(conn, sym, ref_price=ref_price, mode=rules["mode"])
    if not ok_cls:
        return {"ok": False, "error": info.get("error", "Could not close position")}
    _record_close_and_feedback(
        conn,
        symbol=sym,
        side=str(existing_pos.get("side") or info.get("closed_side") or "long"),
        entry_price=float(existing_pos.get("avg_entry_price") or ref_price),
        exit_price=float(info.get("fill_price") or ref_price),
        qty=float(existing_pos.get("qty") or info.get("qty") or 0.0),
        notional_usd=float(info.get("notional_usd") or 0.0),
        realized_pl=info.get("realized_pl"),
        exit_reason="Manual position close from El Grande Stock Trader",
        info=info,
        rules=rules,
        strategy_override="manual",
        opened_at_fallback=str(existing_pos.get("opened_at") or ""),
    )
    return {"ok": True, "order": info, "message": f"CLOSED {sym} in {rules['mode'].upper()} mode."}


def _should_trigger_target_sweep(
    account: dict[str, Any],
    rules: dict[str, Any],
    *,
    sprinter_session: dict[str, Any] | None = None,
    sprinter_positions: list[dict[str, Any]] | None = None,
) -> bool:
    """True when session started below daily_target_usd (e.g. $1 -> $100) and realized+unrealized hit target."""
    target = float(rules.get("daily_target_usd") or 0.0)
    if target <= 0.0:
        return False
    if rules.get("sprinter_mode") and sprinter_session is not None:
        day_start = float(sprinter_session.get("starting_equity") or 0.0)
        if day_start >= target:
            return False
        eq = _sprinter_sleeve_equity(sprinter_session, sprinter_positions)
        return eq >= target
    eq = float(account.get("equity") or 0.0)
    if eq < target:
        return False
    day_start = float(account.get("last_equity") or account.get("starting_equity") or 0.0)
    if day_start >= target:
        return False
    return True


def execute_profit_sweep(
    conn,
    *,
    reason: str = "",
    manual: bool = False,
) -> dict[str, Any]:
    """Flatten all open positions to cash and sweep profits above base ($1) into the Profit Vault."""
    rules = active_rules()
    mode = rules["mode"]
    base = float(rules["target_reset_base_usd"])
    target = float(rules["daily_target_usd"])
    action = rules["target_action"]

    account = broker.get_account(conn, mode=mode)
    if not account.get("connected"):
        return {"ok": False, "error": account.get("error") or "Brokerage not connected."}

    positions = broker.list_positions(conn, mode=mode)
    # In isolated sprinter_mode, ONLY flatten active sprinter positions — never touch long-term holdings!
    if rules.get("sprinter_mode"):
        sp_sess = trading_store.get_or_create_sprinter_session(
            conn, mode=mode, starting_equity=rules["sprinter_start_usd"], target_usd=target
        )
        sp_syms = set(sp_sess.get("sprinter_symbols") or [])
        positions = [p for p in positions if p["symbol"] in sp_syms]
    closed: list[str] = []
    for pos in list(positions):
        sym = pos["symbol"]
        pos_side = str(pos.get("side") or "long").lower()
        cur_px = float(pos.get("current_price") or pos.get("avg_entry_price") or 0.0)
        ok_c, info = broker.close_position(conn, sym, ref_price=cur_px, mode=mode)
        if ok_c:
            _record_close_and_feedback(
                conn,
                symbol=sym,
                side=pos_side,
                entry_price=float(pos.get("avg_entry_price") or cur_px),
                exit_price=float(info.get("fill_price") or cur_px),
                qty=float(pos.get("qty") or info.get("qty") or 0.0),
                notional_usd=float(info.get("notional_usd") or 0.0),
                realized_pl=info.get("realized_pl"),
                exit_reason=reason or f"Target ${target:,.2f} Hit — Flatten & Profit Sweep",
                info=info,
                rules=rules,
                opened_at_fallback=str(pos.get("opened_at") or ""),
            )
            closed.append(f"CLOSE {pos_side.upper()} {sym}")

    account = broker.get_account(conn, mode=mode)
    eq_before = float(account.get("equity") or 0.0)
    swept = round(max(0.0, eq_before - base), 2)
    note_extra = ""
    status = "swept"

    effective_base = 0.0 if (action == "flatten_withdraw_stop" and not manual and base <= 0.0) else base
    if mode == "sim":
        swept = trading_store.sim_withdraw_to_base(conn, retain_base_usd=effective_base)
        if effective_base <= 0.0:
            note_extra = f"Pulled 100% (${swept:,.2f}) into Profit Vault; trading cash is now $0.00."
        else:
            note_extra = f"Withdrew ${swept:,.2f} to Vault; simulator cash reset to ${effective_base:,.2f}."
    else:
        new_floor = max(float(rules["min_cash_reserve_usd"]), eq_before if effective_base <= 0.0 else swept)
        os.environ["TRADING_MIN_CASH_RESERVE_USD"] = f"{new_floor:.2f}"
        status = "locked_for_withdrawal"
        note_extra = (
            f"Flattened to cash & locked ${new_floor:,.2f} protected cash reserve floor. "
            "Withdraw via https://app.alpaca.markets/live/dashboard/banking"
        )

    autopilot_stopped = False
    if rules.get("sprinter_mode") and not manual:
        trading_store.lock_sprinter_session(
            conn,
            reason=reason or f"Sprinter target ${target:,.2f} HIT — session locked until next trading day",
            mode=mode,
        )
    if action == "flatten_withdraw_stop" and not manual:
        os.environ["TRADING_AUTOPILOT_ENABLED"] = "0"
        autopilot_stopped = True
        try:
            import office_settings
            office_settings.save({"TRADING_AUTOPILOT_ENABLED": "0"})
        except Exception:
            pass
        note_extra += " Autopilot STOPPED automatically — re-fund account and turn Autopilot ON to start a new run."

    sweep_reason = reason or (
        f"Manual profit sweep (${eq_before:,.2f} -> keep ${base:,.2f})"
        if manual else
        f"Daily Target ${target:,.2f} HIT (${eq_before:,.2f} >= ${target:,.2f})"
    )
    trading_store.record_profit_sweep(
        conn,
        mode=mode,
        equity_before=eq_before,
        swept_usd=swept,
        retained_base_usd=base,
        target_usd=target,
        action="manual_sweep" if manual else action,
        status=status,
        note=f"{sweep_reason}. {note_extra}",
    )
    vault_tot = trading_store.total_swept_profit(conn, mode=mode)
    _notify_owner(
        f"[El Grande Trading] TARGET HIT — ${swept:,.2f} Profit Swept ({mode.upper()})",
        f"TOMEY GENERAL COMPANY — DAILY TARGET PROFIT SWEEP\n\n"
        f"{sweep_reason}\n"
        f"Positions Flattened: {len(closed)}\n"
        f"Equity Before Sweep: ${eq_before:,.2f}\n"
        f"Profit Swept / Locked: ${swept:,.2f}\n"
        f"Base Retained In Play: ${base:,.2f}\n"
        f"Cumulative Vault Total ({mode.upper()}): ${vault_tot:,.2f}\n\n"
        f"{note_extra}",
        urgent=True,
    )
    return {
        "ok": True,
        "swept_usd": swept,
        "equity_before": eq_before,
        "retained_base_usd": base,
        "closed_positions": closed,
        "vault_total_usd": vault_tot,
        "action": action,
        "autopilot_stopped": autopilot_stopped,
        "message": (
            f"TARGET HIT! Flattened {len(closed)} position(s), pulled 100% (${swept:,.2f}) into Profit Vault & STOPPED Autopilot. Re-fund to start again."
            if autopilot_stopped else
            f"TARGET HIT! Flattened {len(closed)} position(s), swept ${swept:,.2f} into Profit Vault (kept ${effective_base:,.2f})."
        ),
    }


def run_tick(conn=None, *, force: bool = False, ignore_market_hours: bool = False) -> dict[str, Any]:
    """Run one high-velocity 2-way guarded trading cycle (1-min intraday or 15-min swing)."""
    rules = active_rules()
    if not rules["enabled"] and not force:
        return {"ok": True, "ran": False, "reason": "paused"}
    if not _tick_exec_lock.acquire(blocking=False):
        return {"ok": True, "ran": False, "reason": "already_running"}

    owns = conn is None
    try:
        if conn is None:
            conn = trading_store.connect()
        started = datetime.now().isoformat(timespec="seconds")

        # 1. Scan live movers & watchlist on 5m intraday (or daily for long-term strategies)
        scan_res = scan_watchlist(conn, strategy=rules["strategy"])
        market_open = ignore_market_hours or (rules["mode"] == "sim" and force) or broker.is_market_open(rules["mode"])
        if not market_open:
            trading_store.record_run(
                conn, kind="autopilot", mode=rules["mode"], scanned_count=scan_res["scanned"],
                outcome="market_closed", detail="US equity market closed — movers & signals updated, no orders placed.",
                started_at=started, ended_at=datetime.now().isoformat(timespec="seconds"),
            )
            return {"ok": True, "ran": True, "market_open": False, "scan": scan_res, "orders": 0, "blocked": 0}

        account = broker.get_account(conn, mode=rules["mode"])
        if not account.get("connected"):
            return {"ok": True, "ran": True, "error": account.get("error"), "scan": scan_res, "orders": 0, "blocked": 0}

        # Isolated Single-Day Sprinter Session Lock & Sleeve Initialization (Blueprint Phase 1)
        sprinter_sess: dict[str, Any] | None = None
        if rules["sprinter_mode"]:
            locked, lock_reason = trading_store.is_sprinter_locked_today(conn, mode=rules["mode"])
            if locked:
                trading_store.record_run(
                    conn, kind="autopilot", mode=rules["mode"], scanned_count=scan_res["scanned"],
                    outcome="sprinter_locked", detail=lock_reason[:300],
                    started_at=started, ended_at=datetime.now().isoformat(timespec="seconds"),
                )
                return {
                    "ok": True, "ran": True, "market_open": True, "sprinter_locked": True,
                    "lock_reason": lock_reason, "mode": rules["mode"], "strategy": rules["strategy"],
                    "scan": scan_res, "orders": 0, "blocked": 0, "order_list": [], "blocked_list": [],
                }
            acct_eq = float(account.get("equity") or 0.0)
            start_cap = min(acct_eq, float(rules["sprinter_start_usd"])) if acct_eq > 0 else float(rules["sprinter_start_usd"])
            sprinter_sess = trading_store.get_or_create_sprinter_session(
                conn,
                mode=rules["mode"],
                starting_equity=max(1.0, start_cap),
                target_usd=rules["daily_target_usd"],
            )

        all_positions = broker.list_positions(conn, mode=rules["mode"])
        if rules["sprinter_mode"] and sprinter_sess is not None:
            sprinter_syms = set(sprinter_sess.get("sprinter_symbols") or [])
            positions = [p for p in all_positions if p["symbol"] in sprinter_syms]
        else:
            positions = all_positions

        if (
            rules["daily_target_usd"] > 0
            and rules["target_action"] in ("flatten_sweep_pause", "flatten_withdraw_stop")
            and trading_store.target_hit_today(conn, mode=rules["mode"])
        ):
            trading_store.record_run(
                conn, kind="autopilot", mode=rules["mode"], scanned_count=scan_res["scanned"],
                outcome="target_locked", detail=f"Daily target ${rules['daily_target_usd']:,.2f} already swept today — staying flat.",
                started_at=started, ended_at=datetime.now().isoformat(timespec="seconds"),
            )
            return {
                "ok": True, "ran": True, "market_open": True, "target_locked": True,
                "mode": rules["mode"], "strategy": rules["strategy"], "scan": scan_res,
                "orders": 0, "blocked": 0, "order_list": [], "blocked_list": [],
            }

        if _should_trigger_target_sweep(
            account, rules, sprinter_session=sprinter_sess, sprinter_positions=positions
        ):
            sw = execute_profit_sweep(conn)
            sw_orders = list(sw.get("closed_positions") or []) + [f"SWEEP ${sw.get('swept_usd', 0.0):,.2f} -> Vault"]
            trading_store.record_run(
                conn, kind="target_sweep", mode=rules["mode"], scanned_count=scan_res["scanned"],
                orders_count=len(sw_orders), blocked_count=0, outcome="target_hit",
                detail=sw.get("message", "Daily target swept")[:300],
                started_at=started, ended_at=datetime.now().isoformat(timespec="seconds"),
            )
            if rules["target_action"] in ("flatten_sweep_pause", "flatten_withdraw_stop"):
                return {
                    "ok": True, "ran": True, "market_open": True, "target_hit": True,
                    "sweep": sw, "mode": rules["mode"], "strategy": rules["strategy"],
                    "scan": scan_res, "orders": len(sw_orders), "blocked": 0,
                    "order_list": sw_orders, "blocked_list": [],
                }
            account = broker.get_account(conn, mode=rules["mode"])
            all_positions = broker.list_positions(conn, mode=rules["mode"])
            if rules["sprinter_mode"] and sprinter_sess is not None:
                sprinter_sess = trading_store.get_or_create_sprinter_session(conn, mode=rules["mode"])
                positions = [p for p in all_positions if p["symbol"] in set(sprinter_sess.get("sprinter_symbols") or [])]
            else:
                positions = all_positions
        scan_by_sym = {str(r.get("symbol") or "").upper(): r for r in (scan_res.get("results") or []) if r.get("symbol")}
        wl_map = {}
        for w in trading_store.list_watchlist(conn):
            merged = dict(w)
            live_s = scan_by_sym.get(w["symbol"])
            if live_s:
                merged["flow_imbalance"] = live_s.get("flow_imbalance", 0.0)
                merged["vol_accel"] = live_s.get("vol_accel", merged.get("rvol", 1.0))
                merged["eff_ratio"] = live_s.get("eff_ratio", 0.0)
            wl_map[w["symbol"]] = merged
        orders_placed: list[str] = []
        blocked_notes: list[str] = []

        # 2. End-of-Day flat check for intraday strategies (no overnight gap risk!)
        near_close = (not ignore_market_hours) and rules["is_short_term"] and rules["flatten_eod"] and broker.is_near_market_close()

        macro_state = trading_store.load_macro_state(conn) if rules["use_live_intel"] else {}
        vol_mult = float(macro_state.get("vol_stop_mult") or 1.0)

        # 3. Protect capital FIRST: Trailing Stop-Loss, Hard Stop-Loss, Take-Profit, Time-Stop, Signal Flip, or EOD Flat
        for pos in list(positions):
            sym = pos["symbol"]
            pos_side = str(pos.get("side") or "long").lower()
            plpc = float(pos.get("unrealized_plpc") or 0.0)
            cur_price = float(pos.get("current_price") or (wl_map.get(sym) or {}).get("last_price") or 0.0)
            entry_price = float(pos.get("avg_entry_price") or cur_price)
            peak_price = trading_store.update_position_peak(conn, sym, pos_side, cur_price)
            pos_ctx = trading_store.get_position_context(conn, sym)
            hold_m = _hold_minutes(str(pos_ctx.get("opened_at") or pos.get("opened_at") or ""))
            wl_sig = str((wl_map.get(sym) or {}).get("last_signal") or "HOLD")

            eff_stop_loss = round(abs(rules["stop_loss_pct"]) * vol_mult, 2)
            trail_pct = round(abs(rules["trailing_stop_pct"]) * vol_mult, 2) if rules["trailing_stop_pct"] > 0 else 0.0
            trailing_hit = False
            arm_gain = 0.008 if rules["strategy"] == "hayek_velocity_1m" else 0.015
            if trail_pct > 0 and peak_price > 0 and cur_price > 0:
                if pos_side == "long" and peak_price > entry_price * (1.0 + arm_gain):
                    drawdown = ((peak_price - cur_price) / peak_price) * 100.0
                    trailing_hit = drawdown >= trail_pct
                elif pos_side == "short" and peak_price < entry_price * (1.0 - arm_gain):
                    bounce = ((cur_price - peak_price) / peak_price) * 100.0
                    trailing_hit = bounce >= trail_pct

            time_stop_hit = (
                rules["is_short_term"]
                and rules["time_stop_minutes"] > 0
                and hold_m >= rules["time_stop_minutes"]
                and plpc < 0.5
            )

            exit_reason = ""
            if near_close:
                exit_reason = "End-of-Day flat (closing intraday position before 4:00 PM ET bell)"
            elif plpc <= -eff_stop_loss:
                exit_reason = f"Stop-Loss hit ({plpc:.2f}% <= -{eff_stop_loss:.1f}%)"
            elif rules["per_trade_profit_usd"] > 0 and float(pos.get("unrealized_pl") or 0.0) >= rules["per_trade_profit_usd"]:
                exit_reason = f"Dollar Harvest hit (+${float(pos.get('unrealized_pl') or 0.0):.2f} >= +${rules['per_trade_profit_usd']:.2f} — divest & roll)"
            elif plpc >= abs(rules["take_profit_pct"]):
                exit_reason = f"Take-Profit target hit ({plpc:+.2f}% >= +{rules['take_profit_pct']:.1f}%)"
            elif trailing_hit:
                exit_reason = f"Trailing Stop locked profit (peak ${peak_price:.2f} -> ${cur_price:.2f}, P&L {plpc:+.2f}%)"
            elif time_stop_hit:
                exit_reason = f"Time-Stop ({hold_m:.0f}m >= {rules['time_stop_minutes']}m stagnant at {plpc:+.2f}% — freeing capital)"
            elif pos_side == "long" and wl_sig in ("SELL", "SHORT") and rules["strategy"] != "dividend_dca":
                exit_reason = f"Signal flipped {wl_sig} on LONG position"
            elif pos_side == "short" and wl_sig == "BUY":
                exit_reason = "Signal flipped BUY on SHORT position"

            if exit_reason:
                ok_s, info = broker.close_position(conn, sym, ref_price=cur_price, mode=rules["mode"])
                if ok_s:
                    _record_close_and_feedback(
                        conn,
                        symbol=sym,
                        side=pos_side,
                        entry_price=entry_price,
                        exit_price=cur_price,
                        qty=float(pos.get("qty") or info.get("qty") or 0.0),
                        notional_usd=float(info.get("notional_usd") or 0.0),
                        realized_pl=info.get("realized_pl"),
                        exit_reason=exit_reason,
                        info=info,
                        rules=rules,
                        opened_at_fallback=str(pos.get("opened_at") or ""),
                    )
                    orders_placed.append(f"CLOSE {pos_side.upper()} {sym} ({exit_reason})")

        # Refresh account & positions after exits (keeping sprinter isolation intact)
        account = broker.get_account(conn, mode=rules["mode"])
        all_positions = broker.list_positions(conn, mode=rules["mode"])
        if rules["sprinter_mode"] and sprinter_sess is not None:
            sprinter_sess = trading_store.get_or_create_sprinter_session(conn, mode=rules["mode"])
            positions = [p for p in all_positions if p["symbol"] in set(sprinter_sess.get("sprinter_symbols") or [])]
        else:
            positions = all_positions
        held_syms = {p["symbol"] for p in positions}

        # 4. Evaluate NEW HIGH-CONVICTION ENTRIES (Mandatory Thesis Gate + Spread Filter + Capital Rotation + Brackets)
        if near_close:
            if rules["sprinter_mode"]:
                trading_store.lock_sprinter_session(
                    conn,
                    reason="End-of-Day 15:50 ET sprinter flatten — zero overnight hold",
                    mode=rules["mode"],
                )
            blocked_notes.append("Near 4:00 PM ET close — skipping new intraday entries.")
        elif float(account.get("day_pl_pct") or 0.0) <= -abs(rules["daily_loss_limit_pct"]):
            msg = f"CIRCUIT BREAKER: Intraday P&L {account['day_pl_pct']:.2f}% hit -{rules['daily_loss_limit_pct']:.1f}% limit. New entries paused."
            blocked_notes.append(msg)
            _notify_owner(f"[El Grande Trading] Circuit Breaker Halted ({rules['mode'].upper()})", msg, urgent=True)
        else:
            session_bkt = thesis.current_session_bucket()
            # Watchlist is already sorted by BUY/SHORT + highest ABS(conviction) first!
            for item in trading_store.list_watchlist(conn, active_only=True):
                sig = str(item.get("last_signal") or "HOLD").upper()
                if sig not in ("BUY", "SHORT"):
                    continue
                sym = item["symbol"]
                if sym in held_syms and rules["strategy"] != "dividend_dca":
                    continue
                price = float(item.get("last_price") or 0.0)
                if price <= 0:
                    continue
                if not rules["include_penny_stocks"] and price < 5.0:
                    blocked_notes.append(f"{sym}: Skipped sub-$5 stock (Listed Penny Stocks option disabled).")
                    continue
                entry_side = "short" if sig == "SHORT" else "long"

                # Mandatory Pre-Trade Thesis, Live Spread Filter & Rolling Performance Feedback Gate
                spread_pct = broker.fetch_live_spread_pct(sym, rules["mode"], price)
                perf_fb = trading_store.performance_feedback(
                    conn,
                    mode=rules["mode"],
                    setup_tag=rules["strategy"],
                    sector=str(item.get("sector") or ""),
                    session_bucket=session_bkt,
                )
                causal_bias = intelligence.get_causal_bias(conn, sym) if rules["use_causal_graph"] else None
                item_live = wl_map.get(sym, item)
                th = thesis.build_trade_thesis(
                    sym,
                    entry_side,
                    price,
                    item_live,
                    rules,
                    spread_pct=spread_pct,
                    intel_score=int(item.get("intel_score") or 0),
                    catalyst_summary=str(item.get("catalyst_summary") or ""),
                    sector=str(item.get("sector") or ""),
                    vol_stop_mult=vol_mult,
                    perf_feedback=perf_fb,
                    session_bucket=session_bkt,
                    causal_bias=causal_bias,
                )
                if not th["approved"]:
                    blocked_notes.append(f"{sym}: Thesis blocked — {th['block_reason']}")
                    continue

                # Active Capital Rotation (Blueprint 2.2 Aggressive Flow-Decay Rotation)
                notional = compute_order_notional(account, rules, sprinter_session=sprinter_sess)
                need_slot = (sym not in held_syms and len(positions) >= rules["max_positions"]) or (notional < 1.0)
                cand_conv = abs(int(th.get("conviction") or item.get("conviction") or 0))
                fast_rot_mode = bool(rules["sprinter_mode"] or rules["strategy"] == "hayek_velocity_1m")
                if need_slot and rules["rotate_enabled"] and rules["is_short_term"] and cand_conv >= 80 and positions:
                    best_drop: tuple[float, dict[str, Any], float] | None = None
                    for p_open in positions:
                        p_sym = p_open["symbol"]
                        if p_sym == sym:
                            continue
                        p_side = str(p_open.get("side") or "long").lower()
                        p_plpc = float(p_open.get("unrealized_plpc") or 0.0)
                        p_ctx = trading_store.get_position_context(conn, p_sym)
                        p_hold = _hold_minutes(str(p_ctx.get("opened_at") or p_open.get("opened_at") or ""))
                        p_conv = abs(int(p_ctx.get("conviction") or (wl_map.get(p_sym) or {}).get("conviction") or 0))
                        p_wl = wl_map.get(p_sym) or {}
                        raw_flow = float(p_wl.get("flow_imbalance") or 0.0)
                        dir_flow = raw_flow if p_side == "long" else -raw_flow
                        if fast_rot_mode:
                            # Lower rotation friction when flow stalls (< +0.05) or approaches time_stop without arming +0.8% trail
                            flow_decayed = dir_flow < 0.05
                            near_time_stop = (
                                rules["time_stop_minutes"] > 0
                                and p_hold >= max(1.5, rules["time_stop_minutes"] * 0.60)
                                and p_plpc < 0.8
                            )
                            if not (flow_decayed or near_time_stop):
                                continue
                            if not (-2.0 <= p_plpc <= 0.78):
                                continue
                            if p_hold < 1.0:
                                continue
                            if cand_conv - p_conv < 8:
                                continue
                        else:
                            if not (-1.5 <= p_plpc <= 0.6):
                                continue
                            if p_hold < 10.0:
                                continue
                            if cand_conv - p_conv < 25:
                                continue
                        score_weak = p_plpc - (p_hold * 0.04) + (dir_flow * 0.5)
                        if best_drop is None or score_weak < best_drop[0]:
                            best_drop = (score_weak, p_open, p_hold)
                    if best_drop is not None:
                        _, drop_pos, drop_hold = best_drop
                        drop_sym = drop_pos["symbol"]
                        drop_side = str(drop_pos.get("side") or "long").lower()
                        drop_px = float(drop_pos.get("current_price") or (wl_map.get(drop_sym) or {}).get("last_price") or drop_pos.get("avg_entry_price") or 0.0)
                        rot_reason = (
                            f"Capital Rotation -> {sig} {sym} (stalled {drop_hold:.0f}m at "
                            f"{float(drop_pos.get('unrealized_plpc') or 0.0):+.2f}%, rotating into conv {cand_conv})"
                        )
                        ok_r, info_r = broker.close_position(conn, drop_sym, ref_price=drop_px, mode=rules["mode"])
                        if ok_r:
                            _record_close_and_feedback(
                                conn,
                                symbol=drop_sym,
                                side=drop_side,
                                entry_price=float(drop_pos.get("avg_entry_price") or drop_px),
                                exit_price=drop_px,
                                qty=float(drop_pos.get("qty") or info_r.get("qty") or 0.0),
                                notional_usd=float(info_r.get("notional_usd") or 0.0),
                                realized_pl=info_r.get("realized_pl"),
                                exit_reason=rot_reason,
                                info=info_r,
                                rules=rules,
                                opened_at_fallback=str(drop_pos.get("opened_at") or ""),
                            )
                            orders_placed.append(f"ROTATE OUT {drop_side.upper()} {drop_sym} -> {sym}")
                            account = broker.get_account(conn, mode=rules["mode"])
                            all_positions = broker.list_positions(conn, mode=rules["mode"])
                            if rules["sprinter_mode"] and sprinter_sess is not None:
                                sprinter_sess = trading_store.get_or_create_sprinter_session(conn, mode=rules["mode"])
                                positions = [p for p in all_positions if p["symbol"] in set(sprinter_sess.get("sprinter_symbols") or [])]
                            else:
                                positions = all_positions
                            held_syms = {p["symbol"] for p in positions}
                            notional = compute_order_notional(account, rules, sprinter_session=sprinter_sess)

                if notional < 1.0:
                    blocked_notes.append(f"{sym}: Available compounding size under $1.00.")
                    break
                ok_g, reason = check_entry_guardrails(
                    conn, symbol=sym, side=entry_side, notional_usd=notional,
                    account=account, positions=positions, rules=rules, manual=False,
                )
                if not ok_g:
                    blocked_notes.append(f"{sym}: {reason}")
                    continue
                if entry_side == "short":
                    ok_e, info = broker.submit_short_entry(
                        conn, sym, notional, ref_price=price, mode=rules["mode"],
                        take_profit_price=th["target_price"], stop_loss_price=th["stop_price"],
                        use_bracket=rules["use_bracket_orders"],
                    )
                else:
                    ok_e, info = broker.submit_notional_buy(
                        conn, sym, notional, ref_price=price, mode=rules["mode"],
                        take_profit_price=th["target_price"], stop_loss_price=th["stop_price"],
                        use_bracket=rules["use_bracket_orders"],
                    )
                if ok_e:
                    if rules["sprinter_mode"]:
                        trading_store.register_sprinter_symbol(conn, mode=rules["mode"], symbol=sym)
                        sprinter_sess = trading_store.get_or_create_sprinter_session(conn, mode=rules["mode"])
                    trading_store.update_position_peak(conn, sym, entry_side, info["fill_price"])
                    trading_store.save_position_context(
                        conn,
                        sym,
                        side=entry_side,
                        entry_price=info["fill_price"],
                        setup_tag=rules["strategy"],
                        sector=str(item.get("sector") or ""),
                        session_bucket=session_bkt,
                        target_price=th["target_price"],
                        stop_price=th["stop_price"],
                        est_minutes=th["est_minutes"],
                        conviction=th["conviction"],
                        thesis_text=th["thesis_text"],
                    )
                    trading_store.record_order(
                        conn, symbol=sym, side=sig.lower(), mode=rules["mode"], strategy=rules["strategy"],
                        notional_usd=info["notional_usd"], qty=info["qty"], fill_price=info["fill_price"],
                        status=info["status"], broker_order_id=info.get("broker_order_id", ""),
                        reason=th["thesis_text"],
                    )
                    bracket_tag = " [BRACKET]" if info.get("order_class") == "bracket" else ""
                    orders_placed.append(
                        f"{sig} {sym} ${info['notional_usd']:,.2f} @ ${info['fill_price']:,.2f}{bracket_tag} | {th['thesis_text']}"
                    )
                    account = broker.get_account(conn, mode=rules["mode"])
                    all_positions = broker.list_positions(conn, mode=rules["mode"])
                    if rules["sprinter_mode"] and sprinter_sess is not None:
                        positions = [p for p in all_positions if p["symbol"] in set(sprinter_sess.get("sprinter_symbols") or [])]
                    else:
                        positions = all_positions
                    held_syms = {p["symbol"] for p in positions}
                else:
                    blocked_notes.append(f"{sym} ({sig}): {info.get('error', 'rejected')}")

        if orders_placed:
            _notify_owner(
                f"[El Grande Trading] {len(orders_placed)} Order(s) ({rules['mode'].upper()})",
                "TOMEY GENERAL COMPANY — HIGH-VELOCITY 2-WAY STOCK TRADER\n\n"
                + "\n".join(f"- {o}" for o in orders_placed)
                + f"\n\nEquity: ${account['equity']:,.2f} | Cash: ${account['cash']:,.2f} | Day P&L: ${account['day_pl']:+,.2f} ({account['day_pl_pct']:+.2f}%)",
            )

        trading_store.record_run(
            conn,
            kind="autopilot",
            mode=rules["mode"],
            scanned_count=scan_res["scanned"],
            orders_count=len(orders_placed),
            blocked_count=len(blocked_notes),
            outcome="ok",
            detail=("; ".join(orders_placed or blocked_notes) or "Scanned live movers — waiting for high-conviction setup")[:300],
            started_at=started,
            ended_at=datetime.now().isoformat(timespec="seconds"),
        )
        return {
            "ok": True,
            "ran": True,
            "market_open": True,
            "mode": rules["mode"],
            "scan": scan_res,
            "orders": len(orders_placed),
            "order_list": orders_placed,
            "blocked": len(blocked_notes),
            "blocked_notes": blocked_notes,
        }
    finally:
        if owns and conn is not None:
            conn.close()
        _tick_exec_lock.release()


def start_fast_trader_thread() -> None:
    """Start daemon loop polling every TRADING_POLL_SECONDS (default 60s) during market hours when enabled."""
    global _fast_thread_started
    with _fast_thread_lock:
        if _fast_thread_started:
            return
        _fast_thread_started = True

    def _loop() -> None:
        time.sleep(15.0)
        while True:
            poll_s = 60
            try:
                try:
                    import office_settings  # type: ignore
                    for _k, _v in office_settings.existing().items():
                        if _k.startswith(("TRADING_", "ALPACA_")) and _v is not None:
                            os.environ[_k] = str(_v)
                except Exception:
                    pass
                rules = active_rules()
                poll_s = rules["poll_seconds"]

                # Phase 2: Keep Alpaca WebSocket v2 streaming live trades/quotes when configured
                if rules["enabled"] and rules["use_websocket"] and rules["mode"] in ("paper", "live"):
                    try:
                        conn_ws = trading_store.connect()
                        try:
                            wl_syms = [w["symbol"] for w in trading_store.list_watchlist(conn_ws, active_only=True)[:25]]
                        finally:
                            conn_ws.close()
                        market_data.start_alpaca_stream(symbols=wl_syms)
                    except Exception:
                        pass

                # Phase 2 + 3: Scheduled 08:00-09:29 ET Pre-Market Causal & Catalyst Scanner
                if rules["enabled"] and rules["premarket_scan_enabled"] and screener.is_premarket_window():
                    try:
                        conn_pm = trading_store.connect()
                        try:
                            if rules["use_causal_graph"]:
                                intelligence.refresh_causal_graph(conn_pm)
                            pm_res = screener.scan_premarket_catalysts(
                                conn_pm,
                                include_penny_stocks=rules["include_penny_stocks"],
                                max_spread_pct=rules["max_spread_pct"],
                                limit=20,
                            )
                            pm_syms = [r["symbol"] for r in (pm_res.get("leaders") or [])[:20]]
                            if pm_syms and rules["use_websocket"]:
                                market_data.subscribe_stream_symbols(pm_syms)
                        finally:
                            conn_pm.close()
                    except Exception as exc_pm:
                        log.debug("Pre-market catalyst scan skipped: %s", exc_pm)

                if rules["enabled"] and broker.is_market_open(rules["mode"]):
                    run_tick()
            except Exception as exc:
                log.warning("Fast intraday trader tick error: %s", exc)
            time.sleep(max(5, int(poll_s)))

    threading.Thread(target=_loop, name="eg-fast-trader", daemon=True).start()


def companion_snapshot(conn) -> dict[str, Any]:
    """Compact read-only status summary for the KaiOS flip-phone companion feed."""
    rules = active_rules()
    acct = broker.get_account(conn, mode=rules["mode"])
    positions = broker.list_positions(conn, mode=rules["mode"]) if acct.get("connected") else []
    return {
        "mode": rules["mode"],
        "autopilot_running": rules["enabled"],
        "strategy": rules["strategy"],
        "allow_short": rules["allow_short"],
        "equity": acct.get("equity", 0.0),
        "cash": acct.get("cash", 0.0),
        "day_pl": acct.get("day_pl", 0.0),
        "day_pl_pct": acct.get("day_pl_pct", 0.0),
        "open_positions": len(positions),
        "orders_today": trading_store.orders_today_count(conn, mode=rules["mode"]),
        "daily_target_usd": rules["daily_target_usd"],
        "vault_total_usd": trading_store.total_swept_profit(conn, mode=rules["mode"]),
        "target_hit_today": trading_store.target_hit_today(conn, mode=rules["mode"]),
        "macro_regime": trading_store.load_macro_state(conn).get("regime", "BALANCED"),
        "vix": trading_store.load_macro_state(conn).get("vix", 16.0),
        "win_rate_pct": trading_store.performance_summary(conn, mode=rules["mode"]).get("win_rate_pct", 0.0),
        "avg_r": trading_store.performance_summary(conn, mode=rules["mode"]).get("avg_r", 0.0),
        "closed_trades_count": trading_store.performance_summary(conn, mode=rules["mode"]).get("total_trades", 0),
        "sprinter_mode": rules["sprinter_mode"],
        "sprinter_session": (
            trading_store.get_or_create_sprinter_session(
                conn, mode=rules["mode"], starting_equity=rules["sprinter_start_usd"], target_usd=rules["daily_target_usd"]
            )
            if rules["sprinter_mode"] else None
        ),
        "ws_stream": market_data.stream_status(),
        "premarket_leaders": trading_store.load_premarket_cache(conn, limit=10),
        "causal_top": trading_store.list_top_causal_biases(conn, limit=10),
    }
