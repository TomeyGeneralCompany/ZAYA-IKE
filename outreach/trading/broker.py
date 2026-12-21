"""Unified 2-Way (LONG & SHORT) brokerage connector: Built-In Simulator + Alpaca Paper + Alpaca Live."""

from __future__ import annotations

from datetime import datetime
import math
import os
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from core.logbook import get_logger
from trading import store as trading_store

log = get_logger(__name__)

_ALPACA_URLS = {
    "paper": "https://paper-api.alpaca.markets",
    "live": "https://api.alpaca.markets",
}
_ALPACA_DATA_URL = "https://data.alpaca.markets"


def active_mode() -> str:
    m = os.environ.get("TRADING_MODE", "sim").strip().lower()
    return m if m in ("sim", "paper", "live") else "sim"


def _alpaca_headers() -> dict[str, str]:
    key = os.environ.get("ALPACA_API_KEY", "").strip()
    secret = os.environ.get("ALPACA_API_SECRET", "").strip()
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}


def alpaca_configured() -> bool:
    return bool(os.environ.get("ALPACA_API_KEY", "").strip() and os.environ.get("ALPACA_API_SECRET", "").strip())


def now_eastern() -> datetime:
    try:
        return datetime.now(ZoneInfo("America/New_York"))
    except Exception:
        return datetime.now()


def is_us_market_open_clock() -> bool:
    """US equity regular session hours (Mon-Fri 09:31-15:59 America/New_York)."""
    now_et = now_eastern()
    if now_et.weekday() >= 5:
        return False
    mins = now_et.hour * 60 + now_et.minute
    return (9 * 60 + 31) <= mins <= (15 * 60 + 59)


def is_near_market_close() -> bool:
    """Return True between 15:50 and 16:00 ET (for End-of-Day intraday flat protection)."""
    now_et = now_eastern()
    if now_et.weekday() >= 5:
        return False
    mins = now_et.hour * 60 + now_et.minute
    return (15 * 60 + 50) <= mins <= (16 * 60)


def is_market_open(mode: str | None = None) -> bool:
    m = mode or active_mode()
    if m in ("paper", "live") and alpaca_configured():
        try:
            r = httpx.get(f"{_ALPACA_URLS[m]}/v2/clock", headers=_alpaca_headers(), timeout=8.0)
            if r.status_code == 200:
                return bool((r.json() or {}).get("is_open"))
        except Exception as exc:
            log.debug("Alpaca clock check fell back to local NYSE hours: %s", exc)
    return is_us_market_open_clock()


def get_account(conn, mode: str | None = None) -> dict[str, Any]:
    m = mode or active_mode()
    if m == "sim":
        return trading_store.sim_get_account(conn)
    if not alpaca_configured():
        return {
            "mode": m,
            "connected": False,
            "error": "Enter your Alpaca API Key & Secret in Trading Settings (or switch to Built-In Simulator).",
            "account_label": f"Alpaca {m.upper()} (Not Connected)",
            "cash": 0.0, "buying_power": 0.0, "equity": 0.0, "last_equity": 0.0,
            "day_pl": 0.0, "day_pl_pct": 0.0, "total_pl": 0.0, "positions_count": 0,
            "shorting_enabled": False, "daytrade_count": 0,
        }
    try:
        r = httpx.get(f"{_ALPACA_URLS[m]}/v2/account", headers=_alpaca_headers(), timeout=10.0)
        if r.status_code != 200:
            return {
                "mode": m, "connected": False,
                "error": f"Alpaca HTTP {r.status_code}: {r.text[:140]}",
                "account_label": f"Alpaca {m.upper()} (Auth Error)",
                "cash": 0.0, "buying_power": 0.0, "equity": 0.0, "last_equity": 0.0,
                "day_pl": 0.0, "day_pl_pct": 0.0, "total_pl": 0.0, "positions_count": 0,
                "shorting_enabled": False, "daytrade_count": 0,
            }
        a = r.json() or {}
        equity = float(a.get("equity") or 0.0)
        last_eq = float(a.get("last_equity") or equity)
        cash = float(a.get("cash") or 0.0)
        bp = float(a.get("buying_power") or cash)
        non_margin_bp = a.get("non_marginable_buying_power")
        settled_cash = float(non_margin_bp) if non_margin_bp not in (None, "") else cash
        mult_raw = float(a.get("multiplier") or (2 if a.get("shorting_enabled") else 1))
        acct_type = "cash" if (mult_raw <= 1.0 or not a.get("shorting_enabled")) else "margin"
        day_pl = round(equity - last_eq, 2)
        day_pct = round((day_pl / last_eq * 100.0), 2) if last_eq > 0 else 0.0
        return {
            "mode": m,
            "connected": True,
            "account_label": f"Alpaca {m.upper()} ({a.get('account_number', '')})",
            "cash": round(cash, 2),
            "buying_power": round(max(0.0, bp), 2),
            "settled_cash": round(max(0.0, settled_cash), 2),
            "account_type": acct_type,
            "equity": round(equity, 2),
            "last_equity": round(last_eq, 2),
            "day_pl": day_pl,
            "day_pl_pct": day_pct,
            "total_pl": day_pl,
            "positions_count": 0,
            "shorting_enabled": bool(a.get("shorting_enabled")),
            "daytrade_count": int(a.get("daytrade_count") or 0),
        }
    except Exception as exc:
        return {
            "mode": m, "connected": False, "error": str(exc),
            "account_label": f"Alpaca {m.upper()} (Offline)",
            "cash": 0.0, "buying_power": 0.0, "equity": 0.0, "last_equity": 0.0,
            "day_pl": 0.0, "day_pl_pct": 0.0, "total_pl": 0.0, "positions_count": 0,
            "shorting_enabled": False, "daytrade_count": 0,
        }


def list_positions(conn, mode: str | None = None) -> list[dict[str, Any]]:
    m = mode or active_mode()
    if m == "sim":
        return trading_store.sim_list_positions(conn)
    if not alpaca_configured():
        return []
    try:
        r = httpx.get(f"{_ALPACA_URLS[m]}/v2/positions", headers=_alpaca_headers(), timeout=10.0)
        if r.status_code != 200:
            return []
        out: list[dict[str, Any]] = []
        for p in r.json() or []:
            qty_raw = float(p.get("qty") or 0.0)
            side = str(p.get("side") or ("short" if qty_raw < 0 else "long")).lower()
            out.append({
                "symbol": str(p.get("symbol") or "").upper(),
                "side": side,
                "qty": round(abs(qty_raw), 6),
                "avg_entry_price": round(float(p.get("avg_entry_price") or 0.0), 4),
                "current_price": round(float(p.get("current_price") or 0.0), 4),
                "market_value": round(abs(float(p.get("market_value") or 0.0)), 2),
                "unrealized_pl": round(float(p.get("unrealized_pl") or 0.0), 2),
                "unrealized_plpc": round(float(p.get("unrealized_plpc") or 0.0) * 100.0, 2),
            })
        return out
    except Exception as exc:
        log.warning("Alpaca list_positions failed: %s", exc)
        return []


def is_shortable_on_alpaca(symbol: str, mode: str) -> tuple[bool, str]:
    """Check Alpaca asset shortability & easy-to-borrow flag before submitting a short sell."""
    if mode == "sim":
        return True, "Simulator supports 2-way short selling"
    if not alpaca_configured():
        return False, "Alpaca API keys not configured"
    try:
        r = httpx.get(f"{_ALPACA_URLS[mode]}/v2/assets/{symbol}", headers=_alpaca_headers(), timeout=8.0)
        if r.status_code != 200:
            return False, f"Asset lookup returned HTTP {r.status_code}"
        a = r.json() or {}
        if not a.get("tradable"):
            return False, f"{symbol} is not tradable on Alpaca"
        if not a.get("shortable") or not a.get("easy_to_borrow"):
            return False, f"{symbol} is not easy-to-borrow / shortable on Alpaca right now"
        return True, "Shortable"
    except Exception as exc:
        return False, str(exc)


def clamp_micro_notional(
    equity: float,
    buying_power: float,
    pct_equity: float = 99.0,
    *,
    min_notional_usd: float = 1.0,
    max_order_usd: float = 500.0,
) -> float:
    """Blueprint 2.1 Micro-Capital Notional Floor Override.

    Allows a true $1.00 starting balance to execute instead of failing at $0.99
    (1.00 * 99% = 0.99 < $1.00 Alpaca minimum notional). Clamps to min_notional_usd
    whenever equity >= min_notional_usd and buying_power >= min_notional_usd,
    then applies pct_equity cleanly above $2.00.
    """
    eq = max(0.0, float(equity or 0.0))
    bp = max(0.0, float(buying_power or 0.0))
    floor_usd = max(1.0, float(min_notional_usd or 1.0))
    cap_usd = max(floor_usd, float(max_order_usd or 500.0))
    if bp < floor_usd or max(eq, bp) < floor_usd:
        return 0.0
    raw = eq * (max(1.0, min(100.0, float(pct_equity or 99.0))) / 100.0)
    if eq >= floor_usd and raw < floor_usd:
        target = floor_usd
    else:
        target = max(floor_usd, raw)
    notional = min(target, bp, cap_usd)
    return round(notional, 2) if notional >= floor_usd else 0.0


def fetch_live_spread_pct(symbol: str, mode: str | None = None, ref_price: float = 0.0) -> float:
    """Fetch live bid-ask spread % (Alpaca WebSocket stream -> Alpaca REST quote -> Yahoo quote -> 0.05% sim)."""
    m = mode or active_mode()
    sym = trading_store.clean_symbol(symbol)
    if m == "sim":
        return 0.05
    try:
        from trading import market_data as _md
        ws_sp = _md.get_stream_spread_pct(sym)
        if ws_sp is not None and ws_sp >= 0.0:
            return round(float(ws_sp), 3)
    except Exception:
        pass
    if alpaca_configured():
        try:
            r = httpx.get(
                f"{_ALPACA_DATA_URL}/v2/stocks/{sym}/quotes/latest",
                headers=_alpaca_headers(),
                timeout=4.0,
            )
            if r.status_code == 200:
                q = (r.json() or {}).get("quote") or {}
                bid = float(q.get("bp") or 0.0)
                ask = float(q.get("ap") or 0.0)
                if bid > 0 and ask >= bid:
                    mid = (bid + ask) / 2.0
                    return round(((ask - bid) / mid) * 100.0, 3)
        except Exception as exc:
            log.debug("Alpaca spread quote fallback for %s: %s", sym, exc)
    try:
        r2 = httpx.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
            params={"interval": "5m", "range": "1d"},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=4.0,
        )
        if r2.status_code == 200:
            meta = (((r2.json() or {}).get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
            bid = float(meta.get("bid") or 0.0)
            ask = float(meta.get("ask") or 0.0)
            if bid > 0 and ask >= bid:
                mid = (bid + ask) / 2.0
                return round(((ask - bid) / mid) * 100.0, 3)
    except Exception:
        pass
    return 0.05


def submit_notional_buy(
    conn,
    symbol: str,
    notional_usd: float,
    *,
    ref_price: float,
    mode: str | None = None,
    take_profit_price: float = 0.0,
    stop_loss_price: float = 0.0,
    use_bracket: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """Submit a market LONG entry (supports fractional $1+ OR exchange-native Alpaca bracket orders for >=1 share)."""
    m = mode or active_mode()
    sym = trading_store.clean_symbol(symbol)
    eff_notional = max(1.0, round(float(notional_usd), 2)) if float(notional_usd) >= 0.99 else round(float(notional_usd), 2)
    if m == "sim":
        try:
            fill = trading_store.sim_buy(conn, sym, eff_notional, ref_price)
            return True, {**fill, "status": "filled", "broker_order_id": f"sim-buy-{sym}", "order_class": "sim"}
        except Exception as exc:
            return False, {"error": str(exc)}
    if not alpaca_configured():
        return False, {"error": "Alpaca API keys not configured"}

    whole_qty = int(math.floor(float(notional_usd) / float(ref_price))) if ref_price > 0 else 0
    attach_bracket = (
        use_bracket
        and whole_qty >= 1
        and take_profit_price > ref_price > stop_loss_price > 0
    )
    prefer_whole_qty = (ref_price > 0 and ref_price < 5.0 and whole_qty >= 1)
    if attach_bracket:
        payload: dict[str, Any] = {
            "symbol": sym,
            "qty": str(whole_qty),
            "side": "buy",
            "type": "market",
            "time_in_force": "day",
            "order_class": "bracket",
            "take_profit": {"limit_price": f"{round(float(take_profit_price), 2):.2f}"},
            "stop_loss": {"stop_price": f"{round(float(stop_loss_price), 2):.2f}"},
        }
        order_class = "bracket"
    elif prefer_whole_qty:
        # Most exchange-listed sub-$5 stocks are non-fractionable on Alpaca; send whole-share qty directly.
        payload = {
            "symbol": sym,
            "qty": str(whole_qty),
            "side": "buy",
            "type": "market",
            "time_in_force": "day",
        }
        order_class = "whole_qty"
    else:
        payload = {
            "symbol": sym,
            "notional": f"{max(1.0, round(float(notional_usd), 2)):.2f}",
            "side": "buy",
            "type": "market",
            "time_in_force": "day",
        }
        order_class = "simple"

    try:
        r = httpx.post(
            f"{_ALPACA_URLS[m]}/v2/orders",
            headers=_alpaca_headers(),
            json=payload,
            timeout=12.0,
        )
        # Automatic fallback: if Alpaca rejects a notional order because asset is not fractionable
        # (or rejects a bracket on a sub-$5 / thin-tick stock), immediately retry with whole-share qty if >=1 share.
        if r.status_code not in (200, 201) and whole_qty >= 1 and order_class in ("simple", "bracket"):
            err_low = (r.text or "").lower()
            if order_class == "bracket" or "fraction" in err_low or "notional" in err_low:
                fallback_payload = {
                    "symbol": sym,
                    "qty": str(whole_qty),
                    "side": "buy",
                    "type": "market",
                    "time_in_force": "day",
                }
                r2 = httpx.post(
                    f"{_ALPACA_URLS[m]}/v2/orders",
                    headers=_alpaca_headers(),
                    json=fallback_payload,
                    timeout=12.0,
                )
                if r2.status_code in (200, 201):
                    r = r2
                    order_class = "whole_qty"
        if r.status_code in (200, 201):
            d = r.json() or {}
            px = float(d.get("filled_avg_price") or ref_price)
            used_qty = order_class in ("bracket", "whole_qty")
            qty = float(d.get("filled_qty") or d.get("qty") or (whole_qty if used_qty else (notional_usd / ref_price if ref_price > 0 else 0.0)))
            notional_out = round(qty * px, 2) if used_qty else round(float(notional_usd), 2)
            return True, {
                "symbol": sym, "side": "long",
                "notional_usd": notional_out,
                "qty": round(qty, 6),
                "fill_price": px,
                "status": str(d.get("status") or "accepted"),
                "broker_order_id": str(d.get("id") or ""),
                "order_class": order_class,
            }
        return False, {"error": f"Alpaca HTTP {r.status_code}: {r.text[:160]}"}
    except Exception as exc:
        return False, {"error": str(exc)}


def submit_short_entry(
    conn,
    symbol: str,
    notional_usd: float,
    *,
    ref_price: float,
    mode: str | None = None,
    take_profit_price: float = 0.0,
    stop_loss_price: float = 0.0,
    use_bracket: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """Submit a legal SHORT entry (Simulator supports fractional $1+; Alpaca whole shares with optional bracket legs)."""
    m = mode or active_mode()
    sym = trading_store.clean_symbol(symbol)
    if m == "sim":
        try:
            fill = trading_store.sim_short(conn, sym, notional_usd, ref_price)
            return True, {**fill, "status": "filled", "broker_order_id": f"sim-short-{sym}", "order_class": "sim"}
        except Exception as exc:
            return False, {"error": str(exc)}
    if not alpaca_configured():
        return False, {"error": "Alpaca API keys not configured"}
    ok_s, why = is_shortable_on_alpaca(sym, m)
    if not ok_s:
        return False, {"error": why}
    if ref_price <= 0:
        return False, {"error": f"No reference price for {sym}"}
    # Alpaca short orders require integer whole shares
    whole_qty = int(math.floor(float(notional_usd) / float(ref_price)))
    if whole_qty < 1:
        return False, {
            "error": (
                f"Alpaca short-selling requires >= 1 whole share of {sym} (${ref_price:,.2f}). "
                f"Tip: Trade an inverse ETF like SQQQ/SOXS/TZA/DRIP/KOLD with $1 fractional BUY instead!"
            )
        }
    attach_bracket = (
        use_bracket
        and stop_loss_price > ref_price > take_profit_price > 0
    )
    payload: dict[str, Any] = {
        "symbol": sym,
        "qty": str(whole_qty),
        "side": "sell",
        "type": "market",
        "time_in_force": "day",
    }
    order_class = "simple"
    if attach_bracket:
        payload["order_class"] = "bracket"
        payload["take_profit"] = {"limit_price": f"{round(float(take_profit_price), 2):.2f}"}
        payload["stop_loss"] = {"stop_price": f"{round(float(stop_loss_price), 2):.2f}"}
        order_class = "bracket"
    try:
        r = httpx.post(
            f"{_ALPACA_URLS[m]}/v2/orders",
            headers=_alpaca_headers(),
            json=payload,
            timeout=12.0,
        )
        if r.status_code in (200, 201):
            d = r.json() or {}
            px = float(d.get("filled_avg_price") or ref_price)
            return True, {
                "symbol": sym, "side": "short",
                "notional_usd": round(whole_qty * px, 2),
                "qty": float(whole_qty),
                "fill_price": px,
                "status": str(d.get("status") or "accepted"),
                "broker_order_id": str(d.get("id") or ""),
                "order_class": order_class,
            }
        return False, {"error": f"Alpaca HTTP {r.status_code}: {r.text[:160]}"}
    except Exception as exc:
        return False, {"error": str(exc)}


def close_position(
    conn,
    symbol: str,
    *,
    ref_price: float = 0.0,
    mode: str | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Close an open LONG or SHORT position cleanly (cancels only orders for that symbol)."""
    m = mode or active_mode()
    sym = trading_store.clean_symbol(symbol)
    if m == "sim":
        try:
            fill = trading_store.sim_close_position(conn, sym, ref_price)
            return True, {**fill, "status": "filled", "broker_order_id": f"sim-close-{sym}"}
        except Exception as exc:
            return False, {"error": str(exc)}
    if not alpaca_configured():
        return False, {"error": "Alpaca API keys not configured"}
    try:
        r2 = httpx.delete(
            f"{_ALPACA_URLS[m]}/v2/positions/{sym}",
            params={"cancel_orders": "true"},
            headers=_alpaca_headers(),
            timeout=12.0,
        )
        if r2.status_code in (200, 201, 204):
            d = r2.json() if r2.text and "json" in (r2.headers.get("content-type") or "") else {}
            trading_store.clear_position_peak(conn, sym)
            return True, {
                "symbol": sym,
                "notional_usd": round(float(d.get("notional") or 0.0), 2),
                "qty": round(float(d.get("qty") or 0.0), 6),
                "fill_price": float(d.get("filled_avg_price") or ref_price),
                "status": str(d.get("status") or "closing"),
                "broker_order_id": str(d.get("id") or ""),
            }
        return False, {"error": f"Alpaca HTTP {r2.status_code}: {r2.text[:160]}"}
    except Exception as exc:
        return False, {"error": str(exc)}
