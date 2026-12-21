"""Market-wide live mover & global ADR screener (Alpaca Screener + Yahoo + Nasdaq).

Scans the entire US-listed equity/ADR/ETF universe (gainers, losers, most active,
small-cap breakouts, and optional 2x/3x leveraged & inverse ETFs) with zero
mandatory API keys.
"""

from __future__ import annotations

import os
import re
from typing import Any

import httpx

from core.logbook import get_logger

log = get_logger(__name__)

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# High-liquidity leveraged & inverse ETFs (lets even cash accounts trade downside moves legally!)
LEVERAGED_AND_INVERSE_ETFS: tuple[tuple[str, str], ...] = (
    ("TQQQ", "3x Bull Nasdaq-100"),
    ("SQQQ", "3x Inverse Nasdaq-100 (Short Proxy)"),
    ("SOXL", "3x Bull Semiconductors"),
    ("SOXS", "3x Inverse Semiconductors (Short Proxy)"),
    ("TNA", "3x Bull Russell 2000 Small Cap"),
    ("TZA", "3x Inverse Russell 2000 (Short Proxy)"),
    ("GUSH", "2x Bull Oil & Gas"),
    ("DRIP", "2x Inverse Oil & Gas (Short Proxy)"),
    ("BOIL", "2x Bull Natural Gas"),
    ("KOLD", "2x Inverse Natural Gas (Short Proxy)"),
    ("UVXY", "1.5x Short-Term VIX Volatility"),
)

_CLEAN_SYM_RE = re.compile(r"^[A-Z]{1,5}$")


def _is_tradeable_symbol(sym: str) -> bool:
    s = str(sym or "").upper().strip()
    if not _CLEAN_SYM_RE.match(s):
        return False
    # Skip 5-letter SPAC warrants/rights/units (e.g. EVRLW, ONMDW) which have poor liquidity
    if len(s) == 5 and s[-1] in ("W", "R", "U"):
        return False
    return True


def _fetch_alpaca_movers(
    client: httpx.Client,
    *,
    long_only: bool = False,
    min_price: float = 0.50,
) -> list[dict[str, Any]]:
    key = os.environ.get("ALPACA_API_KEY", "").strip()
    secret = os.environ.get("ALPACA_API_SECRET", "").strip()
    if not (key and secret):
        return []
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    out: list[dict[str, Any]] = []
    try:
        r = client.get(
            "https://data.alpaca.markets/v1beta1/screener/stocks/movers",
            params={"top": "12"},
            headers=headers,
            timeout=10.0,
        )
        if r.status_code == 200:
            d = r.json() or {}
            m_buckets = (("gainers", "Gainer"),) if long_only else (("gainers", "Gainer"), ("losers", "Loser"))
            for bucket, tag in m_buckets:
                for row in d.get(bucket) or []:
                    sym = str(row.get("symbol") or "").upper().strip()
                    px = float(row.get("price") or 0.0)
                    chg = float(row.get("percent_change") or 0.0)
                    if _is_tradeable_symbol(sym) and px >= min_price:
                        out.append({
                            "symbol": sym,
                            "label": f"Alpaca {tag} ({chg:+.1f}%)",
                            "price": px,
                            "change_pct": chg,
                            "source": "alpaca_screener",
                        })
    except Exception as exc:
        log.debug("Alpaca movers screener skipped: %s", exc)
    try:
        r2 = client.get(
            "https://data.alpaca.markets/v1beta1/screener/stocks/most-actives",
            params={"by": "volume", "top": "10"},
            headers=headers,
            timeout=10.0,
        )
        if r2.status_code == 200:
            for row in (r2.json() or {}).get("most_actives") or []:
                sym = str(row.get("symbol") or "").upper().strip()
                if _is_tradeable_symbol(sym):
                    out.append({
                        "symbol": sym,
                        "label": "Alpaca Most Active",
                        "price": 0.0,
                        "change_pct": 0.0,
                        "source": "alpaca_actives",
                    })
    except Exception as exc:
        log.debug("Alpaca most-actives skipped: %s", exc)
    return out


def _fetch_yahoo_screeners(
    client: httpx.Client,
    *,
    long_only: bool = False,
    min_price: float = 0.50,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    buckets = [
        ("small_cap_gainers", "Small-Cap Gainer"),
        ("aggressive_small_caps", "Small-Cap Burst"),
        ("day_gainers", "Top Gainer"),
        ("most_actives", "Most Active"),
    ]
    if not long_only:
        buckets.append(("day_losers", "Top Loser"))
    for scr_id, tag in buckets:
        try:
            r = client.get(
                "https://query2.finance.yahoo.com/v1/finance/screener/predefined/saved",
                params={"scrIds": scr_id, "count": "12"},
                headers={"User-Agent": _UA, "Accept": "application/json"},
                timeout=10.0,
            )
            if r.status_code != 200:
                continue
            quotes = ((r.json() or {}).get("finance", {}).get("result") or [{}])[0].get("quotes") or []
            for q in quotes:
                sym = str(q.get("symbol") or "").upper().strip()
                px = float(q.get("regularMarketPrice") or 0.0)
                chg = float(q.get("regularMarketChangePercent") or 0.0)
                vol = int(q.get("regularMarketVolume") or 0)
                name = str(q.get("shortName") or tag)[:45]
                min_vol = 500_000 if px < 5.0 else 250_000
                if _is_tradeable_symbol(sym) and px >= min_price and (vol == 0 or vol >= min_vol):
                    out.append({
                        "symbol": sym,
                        "label": f"{name} · {tag}",
                        "price": px,
                        "change_pct": round(chg, 2),
                        "volume": vol,
                        "source": f"yahoo_{scr_id}",
                    })
        except Exception as exc:
            log.debug("Yahoo screener %s skipped: %s", scr_id, exc)
    return out


def _fetch_nasdaq_movers(client: httpx.Client, *, min_price: float = 0.50) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        r = client.get(
            "https://api.nasdaq.com/api/marketmovers",
            params={"assetclass": "stocks"},
            headers={
                "User-Agent": _UA,
                "Accept": "application/json, text/plain, */*",
                "Origin": "https://www.nasdaq.com",
                "Referer": "https://www.nasdaq.com/",
            },
            timeout=10.0,
        )
        if r.status_code != 200:
            return out
        stocks = ((r.json() or {}).get("data") or {}).get("STOCKS") or {}
        for sec, tag in (
            ("MostActiveByDollarVolume", "Nasdaq Dollar-Vol"),
            ("MostAdvanced", "Nasdaq Gainer"),
            ("MostDeclined", "Nasdaq Loser"),
            ("Nasdaq100Movers", "Nasdaq-100 Mover"),
        ):
            rows = (stocks.get(sec) or {}).get("table", {}).get("rows") or []
            for row in rows[:8]:
                sym = str(row.get("symbol") or "").upper().strip()
                raw_px = str(row.get("lastSalePrice") or "").replace("$", "").replace(",", "").strip()
                try:
                    px = float(raw_px) if raw_px else 0.0
                except ValueError:
                    px = 0.0
                if _is_tradeable_symbol(sym) and (px == 0.0 or px >= min_price):
                    out.append({
                        "symbol": sym,
                        "label": f"{str(row.get('name') or tag)[:40]} · {tag}",
                        "price": px,
                        "change_pct": 0.0,
                        "source": "nasdaq_movers",
                    })
    except Exception as exc:
        log.debug("Nasdaq movers skipped: %s", exc)
    return out


def discover_market_movers(
    *,
    limit: int = 24,
    include_leveraged: bool = True,
    long_only: bool = False,
    small_cap_focus: bool = False,
    include_penny_stocks: bool = True,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Return top live market-wide movers.

    When include_penny_stocks=True, listed exchange stocks down to $0.50 (with >=500k vol)
    compete equally alongside $5+ equities—never artificially prioritized, just available as an option.
    """
    min_px = 0.50 if include_penny_stocks else 5.00
    owns = client is None
    cli = client or httpx.Client(timeout=12.0)
    try:
        raw: list[dict[str, Any]] = []
        raw.extend(_fetch_alpaca_movers(cli, long_only=long_only, min_price=min_px))
        raw.extend(_fetch_yahoo_screeners(cli, long_only=long_only, min_price=min_px))
        if len(raw) < 10:
            raw.extend(_fetch_nasdaq_movers(cli, min_price=min_px))

        seen: set[str] = set()
        deduped: list[dict[str, Any]] = []

        def _rank_key(item: dict[str, Any]) -> float:
            chg = float(item.get("change_pct") or 0.0)
            px = float(item.get("price") or 0.0)
            src = str(item.get("source") or "")
            if long_only:
                if chg < -1.0:
                    return -100.0 + chg
                score = max(0.0, chg)
            else:
                score = abs(chg)
            if small_cap_focus:
                if "small_cap" in src:
                    score += 6.0
                if 5.0 <= px <= 25.0:
                    score += 5.0
                elif 0.50 <= px < 5.0 and include_penny_stocks:
                    score += 2.5
                elif 25.0 < px <= 60.0:
                    score += 2.5
            return score

        raw.sort(key=_rank_key, reverse=True)
        for item in raw:
            sym = item["symbol"]
            if sym in seen:
                continue
            seen.add(sym)
            deduped.append(item)
            if len(deduped) >= limit:
                break

        if include_leveraged:
            for sym, lbl in LEVERAGED_AND_INVERSE_ETFS:
                if sym not in seen and len(deduped) < limit + len(LEVERAGED_AND_INVERSE_ETFS):
                    seen.add(sym)
                    deduped.append({
                        "symbol": sym,
                        "label": lbl,
                        "price": 0.0,
                        "change_pct": 0.0,
                        "source": "leveraged_etf",
                    })
        return deduped
    finally:
        if owns:
            cli.close()


# =====================================================================
# PHASE 2: PRE-MARKET CATALYST SCANNER (08:00-09:29 ET)
# =====================================================================

def is_premarket_window(dt=None) -> bool:
    """Return True during the 08:00-09:29 ET pre-market catalyst staging window (Mon-Fri)."""
    from trading import broker as _broker
    et_now = _broker.now_eastern()
    if dt is None:
        now = et_now
    elif getattr(dt, "tzinfo", None) is not None and et_now.tzinfo is not None:
        now = dt.astimezone(et_now.tzinfo)
    else:
        now = dt
    if now.weekday() >= 5:
        return False
    mins = now.hour * 60 + now.minute
    return (8 * 60) <= mins < (9 * 60 + 30)


def scan_premarket_catalysts(
    conn,
    *,
    max_results: int = 20,
    limit: int | None = None,
    include_penny_stocks: bool = True,
    max_spread_pct: float = 0.60,
    client: httpx.Client | None = None,
    movers_override: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if limit is not None:
        max_results = int(limit)
    """Cross-sector 08:00-09:29 ET catalyst scanner caching top 10-20 movers.

    Combines live pre-market movers, Austrian Causal Graph biases, SEC 8-K filings,
    volume acceleration, spread tightness, and FINRA short-interest days_to_cover.
    """
    from trading import broker as _broker, intelligence as _intel, store as _store

    owns = client is None
    cli = client or httpx.Client(timeout=10.0, follow_redirects=True)
    try:
        movers = list(movers_override) if movers_override is not None else discover_market_movers(
            limit=max(20, max_results),
            include_leveraged=False,
            long_only=True,
            small_cap_focus=True,
            include_penny_stocks=include_penny_stocks,
            client=cli,
        )
        # Also pull top tickers surfaced by the Austrian Causal Graph (Event X -> Group Y -> Company Z)
        causal_top = _store.list_top_causal_biases(conn, limit=12)
        seen_syms = {str(m.get("symbol") or "").upper() for m in movers}
        for cb in causal_top:
            csym = str(cb.get("symbol") or "").upper()
            if csym and csym not in seen_syms:
                seen_syms.add(csym)
                movers.append({
                    "symbol": csym,
                    "label": f"Causal: {cb.get('demographic_y') or 'Catalyst'}",
                    "price": 0.0,
                    "change_pct": 0.0,
                    "source": "austrian_causal_graph",
                })

        sec_8k = _intel.fetch_recent_sec_8k(client=cli) if movers_override is None else {}
        ranked: list[dict[str, Any]] = []
        for m in movers[:35]:
            sym = _store.clean_symbol(str(m.get("symbol") or ""))
            if not sym:
                continue
            px = float(m.get("price") or 0.0)
            chg = float(m.get("change_pct") or 0.0)
            vol_accel = float(m.get("vol_accel") or (1.0 + max(0.0, abs(chg)) / 4.0))
            spread = float(m.get("spread_pct") if m.get("spread_pct") is not None else _broker.fetch_live_spread_pct(sym, ref_price=px))
            dtc = float(m.get("days_to_cover") or 0.0)
            sec_hit = sec_8k.get(sym)
            sec_bonus = 18.0 if sec_hit else 0.0

            causal_info = _intel.get_causal_bias(conn, sym) if hasattr(_intel, "get_causal_bias") else {"causal_bias_score": 0, "rationale": ""}
            causal_bias = int(causal_info.get("causal_bias_score") or 0)

            # Rank formula: catalyst velocity + causal bias + squeeze fuel + spread tightness
            spread_penalty = max(0.0, (spread - max_spread_pct) * 25.0)
            rank_score = (
                max(0.0, chg) * 2.4
                + max(0.0, vol_accel - 1.0) * 14.0
                + min(25.0, abs(causal_bias) * 0.30)
                + min(18.0, dtc * 3.0)
                + sec_bonus
                - spread_penalty
            )
            notes: list[str] = []
            if sec_hit:
                notes.append(f"8-K: {sec_hit.get('summary', '')[:60]}")
            if causal_bias != 0 and causal_info.get("rationale"):
                notes.append(f"Causal {causal_bias:+d}: {str(causal_info['rationale'])[:70]}")
            if dtc >= 3.0:
                notes.append(f"DTC {dtc:.1f}d")
            ranked.append({
                "symbol": sym,
                "label": str(m.get("label") or sym)[:100],
                "price": px,
                "change_pct": round(chg, 2),
                "vol_accel": round(vol_accel, 2),
                "spread_pct": round(spread, 3),
                "days_to_cover": round(dtc, 2),
                "causal_bias": causal_bias,
                "catalyst_summary": " · ".join(notes) or f"Pre-market mover ({chg:+.1f}%)",
                "rank_score": round(rank_score, 2),
                "source": str(m.get("source") or "premarket"),
            })

        ranked.sort(key=lambda x: x["rank_score"], reverse=True)
        top = ranked[:max(1, min(25, int(max_results)))]
        saved = _store.save_premarket_cache(conn, top)
        for row in top[:15]:
            _store.upsert_watchlist_symbol(conn, row["symbol"], row["label"], is_mover=True)
        return {"ok": True, "cached": saved, "count": saved, "leaders": top}
    finally:
        if owns:
            cli.close()
