"""Mandatory Pre-Trade Thesis, Expectancy Gate & Session-Bucket Classifier.

Every automated entry must produce an explicit expected move %, target price,
stop price, estimated time-to-target, Reward-to-Risk ratio, expected value %,
and a plain one-sentence justification before any order is allowed to execute.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo


def current_session_bucket(dt: datetime | None = None) -> str:
    """Classify regular US equity session into open_hour / midday / power_hour (ET)."""
    if dt is None:
        try:
            dt = datetime.now(ZoneInfo("America/New_York"))
        except Exception:
            dt = datetime.now()
    mins = dt.hour * 60 + dt.minute
    if mins < 10 * 60 + 45:
        return "open_hour"
    if mins < 14 * 60 + 30:
        return "midday"
    return "power_hour"


def _fmt_eta(minutes: int, is_short_term: bool) -> str:
    if not is_short_term:
        days = max(1, round(minutes / 390))
        return f"~{days}d"
    if minutes < 60:
        return f"~{minutes}m"
    hrs = minutes / 60.0
    return f"~{hrs:.1f}h"


def build_trade_thesis(
    symbol: str,
    side: str,
    price: float,
    sig: dict[str, Any],
    rules: dict[str, Any],
    *,
    spread_pct: float = 0.05,
    intel_score: int = 0,
    catalyst_summary: str = "",
    sector: str = "",
    vol_stop_mult: float = 1.0,
    perf_feedback: dict[str, Any] | None = None,
    session_bucket: str | None = None,
    causal_bias: dict[str, Any] | int | None = None,
) -> dict[str, Any]:
    """Compute quantitative trade thesis and enforce R:R, expectancy, spread & feedback gates."""
    sym = str(symbol or "").upper().strip()
    s = "short" if str(side or "").lower() == "short" else "long"
    px = max(0.0001, float(price or 0.0))
    is_short_term = bool(rules.get("is_short_term", True))
    strat = str(rules.get("strategy") or "hayek_price_discovery")
    bucket = session_bucket or current_session_bucket()

    raw_conv = abs(int(sig.get("conviction") or 0))
    # Long-term daily strategies do not always emit a 0-100 intraday conviction; default conservatively to 68
    conviction = raw_conv if raw_conv > 0 else (68 if not is_short_term else 50)

    rvol = max(0.2, float(sig.get("rvol") or 1.0))
    vol_accel = max(0.2, float(sig.get("vol_accel") or rvol))
    flow_imb = float(sig.get("flow_imbalance") or 0.0)

    # Phase 3: Austrian Causal Graph bounded conviction modifier (-25..+25 pts)
    # Strictly requires live tape confirmation (flow_imbalance & vol_accel) before boosting
    # so the engine never fights active tape liquidity on a stale narrative.
    causal_score = 0
    causal_rationale = ""
    if isinstance(causal_bias, dict):
        causal_score = max(-100, min(100, int(causal_bias.get("causal_bias_score") or 0)))
        causal_rationale = str(causal_bias.get("rationale") or "")
    elif isinstance(causal_bias, (int, float)):
        causal_score = max(-100, min(100, int(causal_bias)))

    raw_causal_mod = max(-25, min(25, int(round(causal_score * 0.25))))
    aligned_causal_mod = raw_causal_mod if s == "long" else -raw_causal_mod
    if is_short_term:
        tape_confirms = (
            (flow_imb >= 0.05 and vol_accel >= 1.15)
            if s == "long"
            else (flow_imb <= -0.05 and vol_accel >= 1.15)
        )
    else:
        tape_confirms = vol_accel >= 1.05

    causal_tape_confirmed = bool(aligned_causal_mod > 0 and tape_confirms)
    if aligned_causal_mod > 0:
        causal_modifier = aligned_causal_mod if tape_confirms else 0
    else:
        # Always respect adverse causal headwinds defensively
        causal_modifier = aligned_causal_mod

    conviction = max(0, min(100, conviction + causal_modifier))
    raw_atr = float(sig.get("atr_pct") or 0.0)
    stop_cap = max(0.6, abs(float(rules.get("stop_loss_pct") or 2.5)) * max(0.8, float(vol_stop_mult or 1.0)))
    tp_cap = max(1.0, abs(float(rules.get("take_profit_pct") or 6.0)))
    atr_pct = raw_atr if raw_atr > 0.05 else max(0.8, round(stop_cap * 0.45, 2))

    # Risk %: tighter of volatility-calibrated stop (1.45x 5m ATR) and configured stop-loss cap
    risk_pct = round(max(0.6, min(stop_cap, atr_pct * 1.45)), 2)

    fb = perf_feedback or {}
    perf_mult = max(0.65, min(1.25, float(fb.get("multiplier") or 1.0)))
    fb_trades = int(fb.get("trades") or 0)
    fb_wr = float(fb.get("win_rate") or 0.5)

    # Expected directional move % driven by ATR, conviction, RVOL, directional live intel, and feedback edge
    conv_span = max(0.0, (conviction - 50) / 50.0)  # 0.0 .. 1.0
    if is_short_term:
        impulse_bars = 2.8 + conv_span * 4.2  # 2.8 .. 7.0 five-minute bars of follow-through
    else:
        impulse_bars = 4.4 + conv_span * 3.0  # multi-day swing expansion
    rvol_boost = min(1.45, max(0.75, 1.0 + 0.22 * (rvol - 1.0)))
    dir_intel = int(intel_score) if s == "long" else -int(intel_score)
    intel_boost = 1.0 + max(-0.24, min(0.32, dir_intel / 55.0))

    raw_move = atr_pct * impulse_bars * 0.60 * rvol_boost * intel_boost * perf_mult
    max_move = min(28.0, max(tp_cap, 8.0) * 1.45)
    expected_move_pct = round(max(0.4, min(max_move, raw_move)), 2)

    # Directional target & stop prices
    if s == "short":
        target_price = round(max(0.01, px * (1.0 - expected_move_pct / 100.0)), 4)
        stop_price = round(px * (1.0 + risk_pct / 100.0), 4)
        move_sign = "-"
    else:
        target_price = round(px * (1.0 + expected_move_pct / 100.0), 4)
        stop_price = round(max(0.01, px * (1.0 - risk_pct / 100.0)), 4)
        move_sign = "+"

    # Estimated time to reach target
    if strat == "hayek_velocity_1m":
        bars_needed = expected_move_pct / max(0.25, atr_pct * (0.75 + 0.15 * min(rvol, 3.0)))
        est_minutes = int(max(2, min(30, round(bars_needed * 2.5))))
    elif is_short_term:
        bars_needed = expected_move_pct / max(0.30, atr_pct * (0.70 + 0.15 * min(rvol, 3.0)))
        est_minutes = int(max(10, min(180, round(bars_needed * 8.0))))
    else:
        est_minutes = int(max(390, min(3900, round((expected_move_pct / max(0.5, atr_pct)) * 390))))

    rr_ratio = round(expected_move_pct / max(0.25, risk_pct), 2)

    # Calibrated win probability blended with observed historical win rate
    base_prob = 0.36 + conv_span * 0.24 + max(-0.06, min(0.08, dir_intel / 160.0))
    if fb_trades >= 4:
        weight = min(0.50, fb_trades / 16.0)
        win_prob = (1.0 - weight) * base_prob + weight * fb_wr
    else:
        win_prob = base_prob
    win_prob = round(max(0.20, min(0.72, win_prob)), 3)

    sp = max(0.0, float(spread_pct or 0.0))
    expected_value_pct = round(
        (win_prob * expected_move_pct) - ((1.0 - win_prob) * risk_pct) - sp,
        2,
    )

    # Hard quantitative approval gates
    sprinter_mode = bool(rules.get("sprinter_mode", False))
    max_spread = float(rules.get("max_spread_pct") or 0.60)
    sub5_vel_block = False
    if px < 5.0:
        if sprinter_mode:
            # Blueprint 2.1 #2: Fractional $1.00 sprinter orders cannot absorb wide spreads;
            # cap sub-$5 spreads strictly at <= 0.60% and require vol_accel >= 1.50x (or ultra-tight <= 0.35% NBBO).
            max_spread = min(max_spread, 0.60)
            if vol_accel < 1.50 and sp > 0.35:
                sub5_vel_block = True
        elif bool(rules.get("include_penny_stocks", True)):
            # Non-sprinter penny-stock allowance: $0.01 tick on $1.00 is 1.0%; allow up to 1.50% while deducting EV.
            max_spread = max(max_spread, 1.50)
    min_rr = float(rules.get("min_rr_ratio") or 1.8)
    approved = True
    block_reason = ""

    if sp > max_spread:
        approved = False
        block_reason = f"Spread too wide ({sp:.2f}% > {max_spread:.2f}% max)"
    elif sub5_vel_block:
        approved = False
        block_reason = (
            f"Sub-$5 sprinter fee/spread buffer: vol_accel {vol_accel:.2f}x < 1.50x "
            f"with spread {sp:.2f}% > 0.35%"
        )
    elif bool(fb.get("throttled")):
        approved = False
        block_reason = str(fb.get("throttle_reason") or f"Auto-throttled weak setup bucket ({strat}/{bucket})")
    elif rr_ratio < min_rr:
        approved = False
        block_reason = f"R/R {rr_ratio:.2f}:1 below {min_rr:.2f}:1 minimum (exp {move_sign}{expected_move_pct:.2f}% vs risk -{risk_pct:.2f}%)"
    elif expected_value_pct <= 0.0:
        approved = False
        block_reason = f"Non-positive expectancy (EV {expected_value_pct:+.2f}% after {sp:.2f}% spread)"

    # Plain one-sentence justification grounded in actual live numbers & catalysts
    strat_label = {
        "hayek_velocity_1m": "Hayek 1m",
        "hayek_price_discovery": "Hayek",
        "intraday_scalp_both": "Scalp",
        "orb_breakout": "ORB",
        "vwap_reversion": "VWAP",
        "momentum_sma": "Momentum",
        "mean_reversion_rsi": "RSI Reversion",
        "dividend_dca": "DCA",
    }.get(strat, strat)
    signed_conv = f"+{conviction}" if s == "long" else f"-{conviction}"
    drivers = [f"{strat_label} {signed_conv}", f"RVOL {rvol:.1f}x"]
    cat_clean = str(catalyst_summary or "").strip()
    if cat_clean and not cat_clean.lower().startswith("no major"):
        drivers.append(cat_clean[:70])
    elif sector:
        drivers.append(sector[:32])
    if causal_modifier != 0:
        drivers.append(f"Austrian causal {causal_modifier:+d}")
    if fb_trades >= 4 and abs(perf_mult - 1.0) >= 0.05:
        drivers.append(f"edge {perf_mult:.2f}x")

    eta_str = _fmt_eta(est_minutes, is_short_term)
    thesis_text = (
        f"{s.upper()} {sym} @ ${px:,.2f} -> target ${target_price:,.2f} "
        f"({move_sign}{expected_move_pct:.1f}% in {eta_str}) on {', '.join(drivers)}; "
        f"stop ${stop_price:,.2f} (-{risk_pct:.1f}%, {rr_ratio:.1f}:1 R/R, EV {expected_value_pct:+.2f}%, spread {sp:.2f}%)."
    )

    return {
        "symbol": sym,
        "side": s,
        "entry_price": round(px, 4),
        "expected_move_pct": expected_move_pct,
        "target_price": target_price,
        "stop_price": stop_price,
        "risk_pct": risk_pct,
        "est_minutes": est_minutes,
        "eta_label": eta_str,
        "rr_ratio": rr_ratio,
        "win_prob": win_prob,
        "expected_value_pct": expected_value_pct,
        "spread_pct": round(sp, 3),
        "conviction": conviction,
        "setup_tag": strat,
        "sector": str(sector or ""),
        "session_bucket": bucket,
        "perf_multiplier": round(perf_mult, 2),
        "causal_bias_score": causal_score,
        "causal_modifier": causal_modifier,
        "causal_tape_confirmed": causal_tape_confirmed,
        "causal_rationale": causal_rationale,
        "approved": approved,
        "block_reason": block_reason,
        "thesis_text": thesis_text,
    }
