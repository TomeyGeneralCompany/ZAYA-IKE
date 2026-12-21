"""Real-Data Historical 5-Minute Intraday Walk-Forward Backtester for El Grande Stock Trader.

Pulls ACTUAL historical 5-minute OHLCV bars (last 5 trading sessions, ~390 bars/symbol)
from live exchange feeds (Alpaca / Yahoo query2), replays the selected strategy bar-by-bar
chronologically (including SPY benchmark-relative Hayekian dispersion), applies realistic
0.05% spread/slippage, stop-loss, trailing stop, take-profit, % equity compounding, and
$100 profit-sweep vault rules, and returns empirical win rate, profit factor, drawdown,
and trade-by-trade audit log.
"""

from __future__ import annotations

from typing import Any

import httpx

from trading import broker, engine, intelligence, market_data, store as trading_store, thesis


def run_real_data_backtest(
    conn=None,
    *,
    symbols: list[str] | None = None,
    strategy: str | None = None,
    starting_cash: float = 100.0,
    max_symbols: int = 8,
    slippage_bps: float = 5.0,
    bar_interval: str | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Replay actual historical 5-minute market bars through the live strategy engine."""
    rules = engine.active_rules()
    strat = str(strategy or rules["strategy"]).strip().lower()
    if strat not in engine.ALL_STRATEGIES:
        strat = "hayek_price_discovery"
    use_intraday = strat in market_data.SHORT_TERM_STRATEGIES
    allow_short = bool(rules["allow_short"])
    stop_loss_pct = float(rules["stop_loss_pct"])
    take_profit_pct = float(rules["take_profit_pct"])
    trailing_stop_pct = float(rules["trailing_stop_pct"])
    pos_size_pct = float(rules["position_size_pct"])
    sizing_mode = str(rules["sizing_mode"])
    max_order_usd = float(rules["max_order_usd"])
    max_positions = int(rules["max_positions"])
    daily_target = float(rules["daily_target_usd"])
    reset_base = float(rules["target_reset_base_usd"])

    if not symbols:
        if conn is not None:
            wl = trading_store.list_watchlist(conn, active_only=True)
            symbols = [w["symbol"] for w in wl[:max_symbols]]
        else:
            symbols = ["NVDA", "TSLA", "TQQQ", "SQQQ", "SOXL", "SOXS", "SPY", "QQQ"][:max_symbols]

    clean_syms = [trading_store.clean_symbol(s) for s in symbols if trading_store.clean_symbol(s)]
    clean_syms = list(dict.fromkeys(clean_syms))[:max_symbols]

    owns_client = client is None
    if owns_client:
        client = httpx.Client(timeout=12.0, follow_redirects=True)

    series: dict[str, list[dict[str, float]]] = {}
    spy_bars: list[dict[str, float]] = []
    sources: dict[str, str] = {}
    try:
        iv = str(bar_interval or ("1m" if strat == "hayek_velocity_1m" else "5m")).strip().lower()
        if iv not in ("1m", "5m"):
            iv = "5m"
        if use_intraday:
            spy_bars, spy_src = market_data.fetch_intraday_bars("SPY", interval=iv, client=client)
            if spy_bars:
                sources["SPY"] = spy_src
            for sym in clean_syms:
                if sym == "SPY" and spy_bars:
                    series[sym] = spy_bars
                    continue
                bars, src = market_data.fetch_intraday_bars(sym, interval=iv, client=client)
                if len(bars) >= 35:
                    series[sym] = bars
                    sources[sym] = src
        else:
            for sym in clean_syms:
                closes, src = market_data.fetch_daily_closes(sym, client=client)
                if len(closes) >= 55:
                    series[sym] = [{"o": c, "h": c, "l": c, "c": c, "v": 100000.0} for c in closes]
                    sources[sym] = src
    finally:
        if owns_client:
            client.close()

    if not series:
        return {
            "ok": False,
            "error": "Could not fetch enough historical bars for backtest symbols.",
            "strategy": strat,
        }

    # Align on shortest bar count across symbols so we step chronologically without look-ahead bias
    min_len = min(len(v) for v in series.values())
    if spy_bars:
        min_len = min(min_len, len(spy_bars))
    warmup = 30 if use_intraday else 52
    if min_len <= warmup + 2:
        return {
            "ok": False,
            "error": f"Insufficient bar history ({min_len} bars) to replay {strat}.",
            "strategy": strat,
        }

    aligned = {sym: bars[-min_len:] for sym, bars in series.items()}
    aligned_spy = spy_bars[-min_len:] if spy_bars else []

    slip = max(0.0, float(slippage_bps)) / 10000.0
    cash = max(1.0, float(starting_cash))
    start_eq = cash
    vault = 0.0
    sweep_count = 0
    open_pos: dict[str, dict[str, Any]] = {}
    trades: list[dict[str, Any]] = []
    peak_total = cash
    max_dd_pct = 0.0

    def _equity_at(step_i: int) -> float:
        eq = cash
        for sym, pos in open_pos.items():
            px = aligned[sym][step_i]["c"]
            cost = pos["qty"] * pos["entry"]
            if pos["side"] == "short":
                pnl = (pos["entry"] - px) * pos["qty"]
                eq += max(0.0, cost + pnl)
            else:
                eq += pos["qty"] * px
        return eq

    def _close_pos(sym: str, raw_px: float, reason: str, step_i: int) -> None:
        nonlocal cash
        pos = open_pos.pop(sym)
        side = pos["side"]
        fill = raw_px * (1.0 + slip) if side == "short" else raw_px * (1.0 - slip)
        cost = pos["qty"] * pos["entry"]
        pnl = (pos["entry"] - fill) * pos["qty"] if side == "short" else (fill - pos["entry"]) * pos["qty"]
        proceeds = max(0.0, cost + pnl)
        cash += proceeds
        pnl_pct = (pnl / cost * 100.0) if cost > 0 else 0.0
        trades.append({
            "bar": step_i,
            "symbol": sym,
            "side": side.upper(),
            "entry": round(pos["entry"], 3),
            "exit": round(fill, 3),
            "pnl_usd": round(pnl, 2),
            "pnl_pct": round(pnl_pct, 2),
            "reason": reason,
        })

    for i in range(warmup, min_len):
        bench_s, bench_sess = (0.0, 0.0)
        if aligned_spy and strat == "hayek_price_discovery":
            bench_s, bench_sess = market_data.benchmark_returns(aligned_spy[: i + 1])

        # 1. Evaluate signals for all symbols strictly using bars[:i+1] (zero look-ahead!)
        signals: list[tuple[str, dict[str, Any], float]] = []
        for sym, bars in aligned.items():
            window = bars[: i + 1]
            px = window[-1]["c"]
            if use_intraday:
                sig = market_data.evaluate_intraday_signal(
                    window,
                    strategy=strat,
                    allow_short=allow_short,
                    bench_ret_short=bench_s if sym != "SPY" else 0.0,
                    bench_ret_session=bench_sess if sym != "SPY" else 0.0,
                )
            else:
                sig = market_data.evaluate_signal([b["c"] for b in window], strategy=strat)
            signals.append((sym, sig, px))
        sig_map = {sym: sig for sym, sig, _ in signals}

        # 2. Check automatic $100 target sweep (only if started below target)
        cur_eq = _equity_at(i)
        if daily_target > 0 and start_eq < daily_target and cur_eq >= daily_target:
            for sym in list(open_pos.keys()):
                _close_pos(sym, aligned[sym][i]["c"], f"Target ${daily_target:,.0f} Sweep", i)
            swept = round(max(0.0, cash - reset_base), 2)
            vault += swept
            cash = round(min(cash, reset_base), 2)
            sweep_count += 1
            cur_eq = cash

        # 3. Manage open positions (Hard SL, Take-Profit, Trailing Stop, Signal Flip)
        for sym in list(open_pos.keys()):
            pos = open_pos[sym]
            px = aligned[sym][i]["c"]
            side = pos["side"]
            entry = pos["entry"]
            if side == "long":
                pos["peak"] = max(pos["peak"], px)
                plpc = ((px - entry) / entry) * 100.0
                trail_hit = (
                    trailing_stop_pct > 0
                    and pos["peak"] > entry * 1.015
                    and ((pos["peak"] - px) / pos["peak"]) * 100.0 >= trailing_stop_pct
                )
            else:
                pos["peak"] = min(pos["peak"], px)
                plpc = ((entry - px) / entry) * 100.0
                trail_hit = (
                    trailing_stop_pct > 0
                    and pos["peak"] < entry * 0.985
                    and ((px - pos["peak"]) / pos["peak"]) * 100.0 >= trailing_stop_pct
                )
            s_now = sig_map.get(sym, {}).get("signal", "HOLD")
            reason = ""
            if plpc <= -abs(stop_loss_pct):
                reason = f"Stop-Loss ({plpc:.1f}%)"
            elif plpc >= abs(take_profit_pct):
                reason = f"Take-Profit ({plpc:+.1f}%)"
            elif trail_hit:
                reason = f"Trailing Stop ({plpc:+.1f}%)"
            elif side == "long" and s_now in ("SELL", "SHORT"):
                reason = f"Flip {s_now}"
            elif side == "short" and s_now == "BUY":
                reason = "Flip BUY"
            if reason:
                _close_pos(sym, px, reason, i)

        # 4. Open new highest-conviction entries
        signals.sort(key=lambda x: abs(int(x[1].get("conviction") or 0)), reverse=True)
        for sym, sig, px in signals:
            if len(open_pos) >= max_positions or sym in open_pos:
                continue
            s_dir = sig["signal"]
            if s_dir not in ("BUY", "SHORT"):
                continue
            if cash < 1.0 or px <= 0:
                break
            eq_now = _equity_at(i)
            if sizing_mode == "pct_equity":
                notional = broker.clamp_micro_notional(
                    eq_now, cash, pct_equity=pos_size_pct, min_notional_usd=1.0, max_order_usd=max_order_usd
                )
            else:
                notional = min(max_order_usd, cash)
            if notional < 1.0:
                continue
            side = "short" if s_dir == "SHORT" else "long"
            fill = px * (1.0 - slip) if side == "short" else px * (1.0 + slip)
            qty = notional / fill
            cash -= notional
            open_pos[sym] = {"side": side, "qty": qty, "entry": fill, "peak": fill}

        tot_wealth = _equity_at(i) + vault
        if tot_wealth > peak_total:
            peak_total = tot_wealth
        dd = ((peak_total - tot_wealth) / peak_total * 100.0) if peak_total > 0 else 0.0
        if dd > max_dd_pct:
            max_dd_pct = dd

    # Flatten any open positions at final bar for clean mark-to-market accounting
    for sym in list(open_pos.keys()):
        _close_pos(sym, aligned[sym][-1]["c"], "End of Backtest Window", min_len - 1)

    end_eq = round(cash, 2)
    total_wealth = round(end_eq + vault, 2)
    ret_pct = round(((total_wealth - start_eq) / start_eq) * 100.0, 2) if start_eq > 0 else 0.0
    wins = [t for t in trades if t["pnl_usd"] > 0]
    losses = [t for t in trades if t["pnl_usd"] <= 0]
    gross_win = sum(t["pnl_usd"] for t in wins)
    gross_loss = abs(sum(t["pnl_usd"] for t in losses))
    pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
    win_rate = round((len(wins) / len(trades)) * 100.0, 1) if trades else 0.0

    return {
        "ok": True,
        "strategy": strat,
        "timeframe": f"{iv} intraday" if use_intraday else "1d daily",
        "bar_interval": iv if use_intraday else "1d",
        "symbols_tested": list(aligned.keys()),
        "bars_replayed": min_len - warmup,
        "starting_equity": round(start_eq, 2),
        "ending_equity": end_eq,
        "swept_vault_usd": round(vault, 2),
        "sweep_count": sweep_count,
        "total_wealth_usd": total_wealth,
        "total_return_pct": ret_pct,
        "trades_count": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": win_rate,
        "profit_factor": pf,
        "max_drawdown_pct": round(max_dd_pct, 2),
        "recent_trades": trades[-15:][::-1],
        "message": (
            f"Real-Data Backtest ({strat}, {len(aligned)} symbols, {min_len - warmup} bars): "
            f"${start_eq:,.2f} -> ${total_wealth:,.2f} ({ret_pct:+.2f}%) · "
            f"{len(trades)} trades ({win_rate:.1f}% win rate, PF {pf:.2f}, Max DD -{max_dd_pct:.2f}%)."
        ),
    }


def run_intraday_event_replay(
    bars_by_symbol: dict[str, list[dict[str, Any]]],
    *,
    events: list[dict[str, Any]] | None = None,
    spy_bars: list[dict[str, Any]] | None = None,
    strategy: str = "hayek_velocity_1m",
    starting_cash: float = 1.0,
    daily_target_usd: float = 100.0,
    stop_loss_pct: float = 1.2,
    take_profit_pct: float = 2.5,
    trailing_stop_pct: float = 0.6,
    time_stop_minutes: int = 6,
    max_spread_pct: float = 0.60,
    spread_pct: float = 0.12,
    position_size_pct: float = 99.0,
    max_order_usd: float = 500.0,
    allow_short: bool = False,
    sprinter_mode: bool = True,
    eod_hhmm: str = "15:50",
    slippage_bps: float = 5.0,
) -> dict[str, Any]:
    """Phase 4 Replay Engine: 1-minute bars + timestamped 8-K/news/Austrian causal events.

    Verifies win rate, profit factor, $1.00 micro-capital floor execution, time_stop_minutes=6,
    trailing stop arming (+0.8% on hayek_velocity_1m), $100 hard target lock, and 15:50 ET EOD flatten
    with zero look-ahead bias (events are ingested only when their bar_index/timestamp arrives).
    """
    clean_series: dict[str, list[dict[str, Any]]] = {}
    for sym, bars in (bars_by_symbol or {}).items():
        s = trading_store.clean_symbol(sym)
        if s and bars and len(bars) >= 24:
            clean_series[s] = list(bars)
    if not clean_series:
        return {"ok": False, "error": "Provide at least one symbol with >= 24 one-minute bars."}

    min_len = min(len(v) for v in clean_series.values())
    if spy_bars:
        min_len = min(min_len, len(spy_bars))
    warmup = 20
    if min_len <= warmup + 2:
        return {"ok": False, "error": f"Need more than {warmup + 2} bars for 1m replay."}

    aligned = {sym: bars[:min_len] for sym, bars in clean_series.items()}
    aligned_spy = list(spy_bars[:min_len]) if spy_bars else []

    # Bucket timestamped events by bar_index so they arrive strictly chronologically
    events_by_bar: dict[int, list[dict[str, Any]]] = {}
    for ev in (events or []):
        idx = int(ev.get("bar_index", warmup))
        idx = max(0, min(min_len - 1, idx))
        events_by_bar.setdefault(idx, []).append(ev)

    conn = trading_store.connect(":memory:")
    try:
        slip = max(0.0, float(slippage_bps)) / 10000.0
        cash = max(1.0, float(starting_cash))
        start_eq = cash
        open_pos: dict[str, dict[str, Any]] = {}
        trades: list[dict[str, Any]] = []
        peak_eq = cash
        max_dd_pct = 0.0
        time_stops = 0
        trailing_stops = 0
        causal_events_applied = 0
        floor_1usd_entries = 0
        target_hit = False
        eod_flattened = False
        session_locked = False
        arm_gain = 0.008 if strategy == "hayek_velocity_1m" else 0.015

        sim_rules = {
            "strategy": strategy,
            "is_short_term": True,
            "allow_short": allow_short,
            "stop_loss_pct": stop_loss_pct,
            "take_profit_pct": take_profit_pct,
            "trailing_stop_pct": trailing_stop_pct,
            "time_stop_minutes": time_stop_minutes,
            "max_spread_pct": max_spread_pct,
            "min_rr_ratio": 1.4,
            "include_penny_stocks": True,
            "sprinter_mode": sprinter_mode,
        }

        def _equity_at(step_i: int) -> float:
            eq = cash
            for sym, pos in open_pos.items():
                px = float(aligned[sym][step_i]["c"])
                if pos["side"] == "short":
                    eq += pos["qty"] * (2.0 * pos["entry"] - px)
                else:
                    eq += pos["qty"] * px
            return eq

        def _close_pos(sym: str, raw_px: float, reason: str, step_i: int) -> None:
            nonlocal cash
            pos = open_pos.pop(sym)
            side = pos["side"]
            fill = raw_px * (1.0 + slip) if side == "short" else raw_px * (1.0 - slip)
            cost = pos["qty"] * pos["entry"]
            if side == "short":
                pnl = (pos["entry"] - fill) * pos["qty"]
                cash += max(0.0, cost + pnl)
            else:
                proceeds = fill * pos["qty"]
                pnl = proceeds - cost
                cash += proceeds
            pnl_pct = (pnl / cost * 100.0) if cost > 0 else 0.0
            trades.append({
                "bar": step_i,
                "hold_minutes": step_i - pos["entry_bar"],
                "symbol": sym,
                "side": side,
                "entry": round(pos["entry"], 4),
                "exit": round(fill, 4),
                "notional": round(cost, 2),
                "pnl_usd": round(pnl, 4),
                "pnl_pct": round(pnl_pct, 2),
                "reason": reason,
            })

        # Ingest any pre-warmup events (e.g., 08:00-09:29 ET pre-market catalysts)
        for pre_i in range(0, warmup):
            for ev in events_by_bar.get(pre_i, []):
                res = intelligence.ingest_causal_event(
                    conn,
                    str(ev.get("headline") or ""),
                    source=str(ev.get("source") or "premarket_8k"),
                    explicit_symbols=ev.get("explicit_symbols"),
                    polarity_hint=int(ev.get("polarity_hint") or 0),
                    ttl_hours=24.0,
                    use_llm=False,
                )
                if res:
                    causal_events_applied += 1

        for i in range(warmup, min_len):
            # 1. Ingest any timestamped 8-K / news events occurring on bar i
            for ev in events_by_bar.get(i, []):
                res = intelligence.ingest_causal_event(
                    conn,
                    str(ev.get("headline") or ""),
                    source=str(ev.get("source") or "sec_8k"),
                    explicit_symbols=ev.get("explicit_symbols"),
                    polarity_hint=int(ev.get("polarity_hint") or 0),
                    ttl_hours=24.0,
                    use_llm=False,
                )
                if res:
                    causal_events_applied += 1

            if session_locked:
                break

            # 2. Check EOD flatten timestamp (15:50 ET)
            first_bar = next(iter(aligned.values()))[i]
            bar_hhmm = str(first_bar.get("et_hhmm") or "")
            if bar_hhmm and bar_hhmm >= eod_hhmm:
                for sym in list(open_pos.keys()):
                    _close_pos(sym, float(aligned[sym][i]["c"]), f"EOD Flatten ({bar_hhmm} ET)", i)
                eod_flattened = True
                session_locked = True
                break

            # 3. Check hard daily target ($100) lock
            cur_eq = _equity_at(i)
            if daily_target_usd > 0 and start_eq < daily_target_usd and cur_eq >= daily_target_usd:
                for sym in list(open_pos.keys()):
                    _close_pos(sym, float(aligned[sym][i]["c"]), f"Daily Target ${daily_target_usd:.0f} Hit (flatten_withdraw_stop)", i)
                target_hit = True
                session_locked = True
                break

            bench_short, bench_sess = (
                market_data.benchmark_returns(aligned_spy[: i + 1]) if aligned_spy else (0.0, 0.0)
            )

            # 4. Evaluate signals on 1-minute window up to bar i
            sigs: dict[str, dict[str, Any]] = {}
            for sym, bars in aligned.items():
                sigs[sym] = market_data.evaluate_intraday_signal(
                    bars[: i + 1],
                    strategy=strategy,
                    allow_short=allow_short,
                    bench_ret_short=bench_short if sym != "SPY" else 0.0,
                    bench_ret_session=bench_sess if sym != "SPY" else 0.0,
                )

            # 5. Manage exits FIRST: Stop-Loss, Take-Profit, Trailing Stop (+0.8% arm), Time-Stop (6m), Signal Flip
            for sym in list(open_pos.keys()):
                pos = open_pos[sym]
                bar = aligned[sym][i]
                px = float(bar["c"])
                side = pos["side"]
                if side == "short":
                    pos["peak"] = min(pos["peak"], float(bar.get("l", px)))
                    plpc = ((pos["entry"] - px) / pos["entry"]) * 100.0
                    armed = pos["peak"] < pos["entry"] * (1.0 - arm_gain)
                    trail_hit = armed and (((px - pos["peak"]) / max(1e-6, pos["peak"])) * 100.0 >= trailing_stop_pct)
                else:
                    pos["peak"] = max(pos["peak"], float(bar.get("h", px)))
                    plpc = ((px - pos["entry"]) / pos["entry"]) * 100.0
                    armed = pos["peak"] > pos["entry"] * (1.0 + arm_gain)
                    trail_hit = armed and (((pos["peak"] - px) / max(1e-6, pos["peak"])) * 100.0 >= trailing_stop_pct)

                hold_m = i - pos["entry_bar"]
                time_hit = time_stop_minutes > 0 and hold_m >= time_stop_minutes and plpc < 0.5
                s_dir = sigs[sym]["signal"]

                reason = ""
                if plpc <= -abs(stop_loss_pct):
                    reason = f"Stop-Loss ({plpc:.2f}%)"
                elif plpc >= abs(take_profit_pct):
                    reason = f"Take-Profit ({plpc:+.2f}%)"
                elif trail_hit:
                    trailing_stops += 1
                    reason = f"Trailing Stop ({plpc:+.2f}%)"
                elif time_hit:
                    time_stops += 1
                    reason = f"Time-Stop ({hold_m}m >= {time_stop_minutes}m stagnant at {plpc:+.2f}%)"
                elif side == "long" and s_dir in ("SELL", "SHORT"):
                    reason = f"Signal flip {s_dir}"
                elif side == "short" and s_dir == "BUY":
                    reason = "Signal flip BUY"

                if reason:
                    _close_pos(sym, px, reason, i)

            # Re-check target after exits
            cur_eq = _equity_at(i)
            if daily_target_usd > 0 and start_eq < daily_target_usd and cur_eq >= daily_target_usd:
                for sym in list(open_pos.keys()):
                    _close_pos(sym, float(aligned[sym][i]["c"]), f"Daily Target ${daily_target_usd:.0f} Hit (flatten_withdraw_stop)", i)
                target_hit = True
                session_locked = True
                break

            # 6. Evaluate new single-slot sprinter entry with Austrian Causal Graph + Thesis Gate
            if len(open_pos) < 1:
                candidates: list[tuple[int, str, str, dict[str, Any]]] = []
                for sym, sig in sigs.items():
                    s_dir = sig["signal"]
                    if s_dir not in ("BUY", "SHORT"):
                        continue
                    side = "short" if s_dir == "SHORT" else "long"
                    px = float(aligned[sym][i]["c"])
                    cb = intelligence.get_causal_bias(conn, sym)
                    th = thesis.build_trade_thesis(
                        sym,
                        side,
                        px,
                        sig,
                        sim_rules,
                        spread_pct=spread_pct,
                        causal_bias=cb,
                    )
                    if th["approved"]:
                        candidates.append((int(th["conviction"]), sym, side, th))
                candidates.sort(key=lambda x: x[0], reverse=True)
                if candidates:
                    _, sym, side, _th = candidates[0]
                    eq_now = _equity_at(i)
                    notional = broker.clamp_micro_notional(
                        eq_now,
                        cash,
                        pct_equity=position_size_pct,
                        min_notional_usd=1.0,
                        max_order_usd=max_order_usd,
                    )
                    if notional >= 1.0:
                        if eq_now <= 1.01 and notional >= 1.0:
                            floor_1usd_entries += 1
                        px = float(aligned[sym][i]["c"])
                        fill = px * (1.0 - slip) if side == "short" else px * (1.0 + slip)
                        open_pos[sym] = {
                            "side": side,
                            "qty": notional / fill,
                            "entry": fill,
                            "peak": fill,
                            "entry_bar": i,
                        }
                        cash -= notional

            eq_end_bar = _equity_at(i)
            if eq_end_bar > peak_eq:
                peak_eq = eq_end_bar
            dd = ((peak_eq - eq_end_bar) / peak_eq * 100.0) if peak_eq > 0 else 0.0
            if dd > max_dd_pct:
                max_dd_pct = dd

        # Final mark-to-market flatten if still open
        for sym in list(open_pos.keys()):
            _close_pos(sym, float(aligned[sym][-1]["c"]), "End of Replay Session", min_len - 1)

        end_eq = round(cash, 2)
        ret_pct = round(((end_eq - start_eq) / start_eq) * 100.0, 2) if start_eq > 0 else 0.0
        wins = [t for t in trades if t["pnl_usd"] > 0]
        losses = [t for t in trades if t["pnl_usd"] <= 0]
        gross_win = sum(t["pnl_usd"] for t in wins)
        gross_loss = abs(sum(t["pnl_usd"] for t in losses))
        pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
        win_rate = round((len(wins) / len(trades)) * 100.0, 1) if trades else 0.0

        return {
            "ok": True,
            "strategy": strategy,
            "bar_interval": "1m",
            "symbols_tested": list(aligned.keys()),
            "bars_replayed": min_len - warmup,
            "starting_equity": round(start_eq, 2),
            "ending_equity": end_eq,
            "total_return_pct": ret_pct,
            "trades_count": len(trades),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate_pct": win_rate,
            "profit_factor": pf,
            "max_drawdown_pct": round(max_dd_pct, 2),
            "time_stops_triggered": time_stops,
            "trailing_stops_triggered": trailing_stops,
            "target_hit": target_hit,
            "eod_flattened": eod_flattened,
            "session_locked": session_locked,
            "causal_events_applied": causal_events_applied,
            "floor_1usd_entries": floor_1usd_entries,
            "trades": trades,
        }
    finally:
        conn.close()
