"""Real-Time Market Intelligence & Fundamental Catalyst Engine for El Grande Stock Trader.

Fleshes out the Hayekian Price-Discovery model with live, primary-source, zero-API-key data:
  1. Cross-Asset Macro & Commodity Price Signals (Yahoo Finance live intraday):
       - Cboe Volatility Index (^VIX)
       - WTI Crude Oil (CL=F), Natural Gas (NG=F), Gold (GC=F)
       - 10-Year US Treasury Yield (^TNX), US Dollar Index (DX-Y.NYB), Bitcoin (BTC-USD)
     Derives a live Hayekian Macro Regime (RISK_ON / RISK_OFF / HIGH_VOL / OIL_SURGE / RATE_SPIKE)
     plus sector-aware directional tailwinds (e.g., Crude Oil surge -> Energy & Marine Tankers;
     10Y yield spike -> pressure on long-duration tech & semiconductors).
  2. Live SEC EDGAR Material Event Filings (Form 8-K via efts.sec.gov):
       - Scans recent SEC 8-K filings with exact SEC Item codes:
         * Bullish/Event: 1.01 (Material Agreement), 2.01 (Acquisition), 2.02 (Earnings), 7.01/8.01
         * Bearish/Distress: 1.03 (Bankruptcy), 3.01 (Delisting), 4.02 (Accounting Restatement), 1.02 (Termination)
       - Auto-surfaces fresh 8-K event tickers directly into the live scanner!
  3. Real-Time Ticker News Catalysts (Yahoo Finance Search API + Google News RSS fallback):
       - Deterministic financial catalyst lexicon (FDA approvals, contracts, buyouts, beats, upgrades,
         offerings/dilution, SEC probes, bankruptcies, guidance cuts, downgrades).
  4. Nasdaq Exchange Fundamentals & Short Interest (api.nasdaq.com):
       - Sector, Industry, 52-Week High/Low proximity, 1-Yr Target, and FINRA Short Interest /
         Days-to-Cover (identifies genuine short-squeeze fuel when paired with bullish order flow).

All network calls use strict timeouts, polite headers, and in-memory TTL caching so the
60-second intraday trading loop stays fast and never trips rate limits.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
import sqlite3
import re
import threading
import time
from typing import Any
import xml.etree.ElementTree as ET

import httpx

from core.logbook import get_logger

log = get_logger(__name__)

_UA_BROWSER = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_UA_SEC = "TomeyGeneralCompany/1.0 (isaiztomey7@gmail.com)"

# Cross-asset Hayekian price signals (raw global supply/demand barometers)
MACRO_SYMBOLS: tuple[tuple[str, str, str], ...] = (
    ("vix", "^VIX", "Cboe VIX (Volatility)"),
    ("oil", "CL=F", "WTI Crude Oil"),
    ("natgas", "NG=F", "Natural Gas"),
    ("gold", "GC=F", "Gold Futures"),
    ("tnx", "^TNX", "10Y Treasury Yield"),
    ("dxy", "DX-Y.NYB", "US Dollar Index"),
    ("btc", "BTC-USD", "Bitcoin"),
)

# Deterministic financial catalyst scoring lexicon (title lowercase substring -> score)
_BULLISH_CATALYSTS: tuple[tuple[str, int], ...] = (
    ("fda approves", 28),
    ("fda approval", 28),
    ("fda clears", 24),
    ("breakthrough therapy", 22),
    ("buyout", 24),
    ("to acquire", 18),
    ("acquisition agreement", 20),
    ("merger agreement", 18),
    ("awarded contract", 22),
    ("wins contract", 22),
    ("billion contract", 24),
    ("million contract", 18),
    ("beats estimates", 20),
    ("earnings beat", 20),
    ("tops estimates", 18),
    ("raises guidance", 22),
    ("raises outlook", 20),
    ("raises forecast", 20),
    ("record revenue", 18),
    ("upgraded to buy", 18),
    ("upgraded to outperform", 18),
    ("upgrades ", 14),
    ("share buyback", 14),
    ("repurchase program", 14),
    ("short squeeze", 14),
    ("surges", 10),
    ("soars", 10),
    ("jumps", 8),
    ("rallies", 8),
    ("breakout", 8),
)

_BEARISH_CATALYSTS: tuple[tuple[str, int], ...] = (
    ("chapter 11", -35),
    ("bankruptcy", -35),
    ("delisting", -30),
    ("sec investigation", -28),
    ("sec probe", -28),
    ("accounting restatement", -30),
    ("restatement", -24),
    ("public offering", -24),
    ("secondary offering", -22),
    ("direct offering", -22),
    ("convertible notes", -16),
    ("dilution", -20),
    ("cuts guidance", -24),
    ("lowers guidance", -24),
    ("lowers outlook", -22),
    ("misses estimates", -20),
    ("earnings miss", -20),
    ("downgraded to sell", -20),
    ("downgraded to underperform", -18),
    ("downgrades ", -14),
    ("clinical trial fails", -30),
    ("fails to meet primary endpoint", -30),
    ("fda rejects", -30),
    ("complete response letter", -26),
    ("recall", -16),
    ("layoffs", -10),
    ("plunges", -10),
    ("tumbles", -10),
    ("slumps", -8),
    ("crashes", -12),
)

# SEC Form 8-K item code catalyst impacts
_SEC_8K_ITEMS: dict[str, tuple[int, str]] = {
    "1.01": (14, "Material Definitive Agreement"),
    "1.02": (-16, "Termination of Material Agreement"),
    "1.03": (-35, "Bankruptcy / Receivership"),
    "2.01": (12, "Acquisition / Disposition Completed"),
    "2.02": (10, "Earnings / Results of Operations"),
    "2.05": (-10, "Restructuring / Exit Costs"),
    "3.01": (-30, "Notice of Delisting"),
    "4.02": (-28, "Non-Reliance / Accounting Restatement"),
    "5.02": (0, "Executive / Board Change"),
    "7.01": (6, "Reg FD Disclosure"),
    "8.01": (6, "Other Material Event"),
}

_TICKER_PAREN_RE = re.compile(r"\(([A-Z]{1,5})\)")

_cache_lock = threading.Lock()
_macro_cache: dict[str, Any] = {"ts": 0.0, "data": {}}
_sec_8k_cache: dict[str, Any] = {"ts": 0.0, "by_symbol": {}, "recent": []}
_ticker_intel_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def clear_caches() -> None:
    """Reset in-memory intelligence caches (primarily for deterministic testing)."""
    with _cache_lock:
        _macro_cache["ts"] = 0.0
        _macro_cache["data"] = {}
        _sec_8k_cache["ts"] = 0.0
        _sec_8k_cache["by_symbol"] = {}
        _sec_8k_cache["recent"] = []
        _ticker_intel_cache.clear()


def _fetch_yahoo_snapshot(client: httpx.Client, symbol: str) -> dict[str, Any] | None:
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{symbol}?range=5d&interval=15m"
    try:
        r = client.get(url, headers={"User-Agent": _UA_BROWSER, "Accept": "application/json"}, timeout=8.0)
        if r.status_code != 200:
            return None
        res = ((r.json() or {}).get("chart") or {}).get("result") or []
        if not res:
            return None
        meta = res[0].get("meta") or {}
        closes = [
            float(c)
            for c in (((res[0].get("indicators") or {}).get("quote") or [{}])[0].get("close") or [])
            if c is not None and float(c) > 0
        ]
        last = float(meta.get("regularMarketPrice") or (closes[-1] if closes else 0.0))
        prev = float(meta.get("chartPreviousClose") or meta.get("previousClose") or (closes[0] if closes else last))
        if last <= 0:
            return None
        chg_pct = round(((last - prev) / prev) * 100.0, 2) if prev > 0 else 0.0
        # 2-hour intraday momentum (last 8 x 15m bars)
        ref_2h = closes[-9] if len(closes) >= 9 else (closes[0] if closes else last)
        chg_2h = round(((last - ref_2h) / ref_2h) * 100.0, 2) if ref_2h > 0 else 0.0
        return {"price": round(last, 3), "change_pct": chg_pct, "change_2h_pct": chg_2h}
    except Exception as exc:
        log.debug("Macro snapshot failed for %s: %s", symbol, exc)
        return None


def fetch_macro_regime(
    *,
    client: httpx.Client | None = None,
    ttl_seconds: int = 180,
) -> dict[str, Any]:
    """Fetch live cross-asset price signals (^VIX, Oil, NatGas, Gold, 10Y Yield, DXY, BTC)."""
    now = time.time()
    with _cache_lock:
        if _macro_cache["data"] and (now - _macro_cache["ts"]) < ttl_seconds:
            return dict(_macro_cache["data"])

    owns = client is None
    if owns:
        client = httpx.Client(timeout=10.0, follow_redirects=True)
    signals: dict[str, dict[str, Any]] = {}
    try:
        for key, sym, label in MACRO_SYMBOLS:
            snap = _fetch_yahoo_snapshot(client, sym)
            if snap:
                signals[key] = {"symbol": sym, "label": label, **snap}
    finally:
        if owns:
            client.close()

    vix_px = float((signals.get("vix") or {}).get("price") or 16.0)
    vix_chg = float((signals.get("vix") or {}).get("change_pct") or 0.0)
    oil_chg = float((signals.get("oil") or {}).get("change_pct") or 0.0)
    ng_chg = float((signals.get("natgas") or {}).get("change_pct") or 0.0)
    tnx_chg = float((signals.get("tnx") or {}).get("change_pct") or 0.0)
    gold_chg = float((signals.get("gold") or {}).get("change_pct") or 0.0)
    dxy_chg = float((signals.get("dxy") or {}).get("change_pct") or 0.0)
    btc_chg = float((signals.get("btc") or {}).get("change_pct") or 0.0)

    # Derive live Hayekian Cross-Asset Regime (zero Keynesian forecasts — pure price signals!)
    tags: list[str] = []
    if vix_px >= 26.0 or vix_chg >= 12.0:
        regime = "HIGH_VOL_STRESS"
        tags.append(f"VIX {vix_px:.1f} ({vix_chg:+.1f}%)")
    elif vix_px >= 20.0 and (tnx_chg >= 2.0 or dxy_chg >= 0.7):
        regime = "RISK_OFF"
        tags.append(f"VIX {vix_px:.1f}, 10Y {tnx_chg:+.1f}%")
    elif vix_px <= 17.5 and btc_chg >= 1.0:
        regime = "RISK_ON"
        tags.append(f"VIX {vix_px:.1f}, BTC {btc_chg:+.1f}%")
    else:
        regime = "BALANCED"
        tags.append(f"VIX {vix_px:.1f}")

    if oil_chg >= 2.0:
        tags.append(f"Oil Surge {oil_chg:+.1f}%")
    elif oil_chg <= -2.0:
        tags.append(f"Oil Drop {oil_chg:+.1f}%")
    if ng_chg >= 3.5:
        tags.append(f"NatGas Surge {ng_chg:+.1f}%")
    elif ng_chg <= -3.5:
        tags.append(f"NatGas Drop {ng_chg:+.1f}%")
    if tnx_chg >= 2.0:
        tags.append(f"Yields Rising {tnx_chg:+.1f}%")
    if gold_chg >= 1.2:
        tags.append(f"Gold Bid {gold_chg:+.1f}%")

    # Dynamic stop-width multiplier: wider stops in high-VIX stress so noise doesn't shake out winners
    vol_stop_mult = 1.35 if vix_px >= 26.0 else (1.15 if vix_px >= 20.0 else 1.0)

    result = {
        "regime": regime,
        "summary": " · ".join(tags),
        "vix": vix_px,
        "vix_change_pct": vix_chg,
        "oil_change_pct": oil_chg,
        "natgas_change_pct": ng_chg,
        "tnx_change_pct": tnx_chg,
        "gold_change_pct": gold_chg,
        "dxy_change_pct": dxy_chg,
        "btc_change_pct": btc_chg,
        "vol_stop_mult": vol_stop_mult,
        "signals": signals,
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    with _cache_lock:
        _macro_cache["ts"] = now
        _macro_cache["data"] = result
    return result


def fetch_recent_sec_8k(
    *,
    days_back: int = 3,
    client: httpx.Client | None = None,
    ttl_seconds: int = 300,
) -> dict[str, Any]:
    """Query SEC EDGAR EFTS for recent Form 8-K material corporate event filings."""
    now = time.time()
    with _cache_lock:
        if _sec_8k_cache["recent"] and (now - _sec_8k_cache["ts"]) < ttl_seconds:
            return {
                "by_symbol": dict(_sec_8k_cache["by_symbol"]),
                "recent": list(_sec_8k_cache["recent"]),
            }

    end_d = date.today()
    start_d = end_d - timedelta(days=max(1, int(days_back)))
    url = (
        f"https://efts.sec.gov/LATEST/search-index?forms=8-K"
        f"&dateRange=custom&startdt={start_d.isoformat()}&enddt={end_d.isoformat()}"
    )
    owns = client is None
    if owns:
        client = httpx.Client(timeout=12.0, follow_redirects=True)
    by_sym: dict[str, dict[str, Any]] = {}
    recent: list[dict[str, Any]] = []
    try:
        r = client.get(url, headers={"User-Agent": _UA_SEC, "Accept": "application/json"}, timeout=10.0)
        if r.status_code == 200:
            hits = ((r.json() or {}).get("hits") or {}).get("hits") or []
            for h in hits[:80]:
                src = h.get("_source") or {}
                names = src.get("display_names") or []
                items = [str(x).strip() for x in (src.get("items") or []) if str(x).strip()]
                fdate = str(src.get("file_date") or "")
                sym = ""
                company = ""
                for nm in names:
                    m = _TICKER_PAREN_RE.search(str(nm))
                    if m:
                        cand = m.group(1)
                        if cand not in ("CIK", "INC", "LLC", "PLC", "LTD", "CORP"):
                            sym = cand
                            company = str(nm).split("(")[0].strip()
                            break
                if not sym:
                    continue
                item_score = 0
                item_labels: list[str] = []
                for code in items:
                    if code in _SEC_8K_ITEMS:
                        sc, desc = _SEC_8K_ITEMS[code]
                        item_score += sc
                        item_labels.append(f"{code} {desc}")
                item_score = max(-35, min(25, item_score))
                entry = {
                    "symbol": sym,
                    "company": company[:60],
                    "file_date": fdate,
                    "items": items[:4],
                    "summary": ", ".join(item_labels[:2]) or f"Form 8-K ({','.join(items[:3])})",
                    "score": item_score,
                }
                recent.append(entry)
                # Keep strongest / most recent 8-K per ticker
                if sym not in by_sym or abs(item_score) > abs(by_sym[sym]["score"]):
                    by_sym[sym] = entry
    except Exception as exc:
        log.debug("SEC EDGAR 8-K scan failed: %s", exc)
    finally:
        if owns:
            client.close()

    with _cache_lock:
        _sec_8k_cache["ts"] = now
        _sec_8k_cache["by_symbol"] = by_sym
        _sec_8k_cache["recent"] = recent[:25]
    return {"by_symbol": by_sym, "recent": recent[:25]}


def score_headline_text(headlines: list[str]) -> tuple[int, str]:
    """Deterministically score news headlines for concrete corporate/market catalysts (-40..+40)."""
    if not headlines:
        return 0, ""
    total = 0
    best_hl = headlines[0]
    best_abs = -1
    for hl in headlines[:6]:
        low = str(hl or "").lower()
        sc = 0
        for phrase, pts in _BULLISH_CATALYSTS:
            if phrase in low:
                sc += pts
        for phrase, pts in _BEARISH_CATALYSTS:
            if phrase in low:
                sc += pts
        total += sc
        if abs(sc) > best_abs:
            best_abs = abs(sc)
            best_hl = str(hl or "")[:110]
    return max(-40, min(40, total)), best_hl


def _fetch_ticker_news(client: httpx.Client, symbol: str) -> list[dict[str, str]]:
    """Fetch real-time ticker headlines from Yahoo Finance Search API with Google News RSS fallback."""
    out: list[dict[str, str]] = []
    # Tier 1: Yahoo Finance Search News
    try:
        url = f"https://query2.finance.yahoo.com/v1/finance/search?q={symbol}&quotesCount=1&newsCount=5"
        r = client.get(url, headers={"User-Agent": _UA_BROWSER, "Accept": "application/json"}, timeout=7.0)
        if r.status_code == 200:
            for item in (r.json() or {}).get("news") or []:
                title = str(item.get("title") or "").strip()
                if title:
                    out.append({
                        "title": title[:140],
                        "publisher": str(item.get("publisher") or "Yahoo")[:40],
                        "link": str(item.get("link") or ""),
                    })
    except Exception as exc:
        log.debug("Yahoo news failed for %s: %s", symbol, exc)

    if out:
        return out[:5]

    # Tier 2: Google News RSS fallback
    try:
        rss_url = f"https://news.google.com/rss/search?q={symbol}+stock&hl=en-US&gl=US&ceid=US:en"
        r = client.get(rss_url, headers={"User-Agent": _UA_BROWSER}, timeout=7.0)
        if r.status_code == 200 and "<item>" in r.text:
            root = ET.fromstring(r.text)
            for item in root.findall(".//item")[:5]:
                t_el = item.find("title")
                if t_el is not None and (t_el.text or "").strip():
                    out.append({"title": str(t_el.text).strip()[:140], "publisher": "Google News", "link": ""})
    except Exception as exc:
        log.debug("Google News RSS failed for %s: %s", symbol, exc)
    return out[:5]


def _fetch_nasdaq_fundamentals(client: httpx.Client, symbol: str) -> dict[str, Any]:
    """Fetch Sector, Industry, 52-Wk range, and FINRA Short Interest / Days-to-Cover from Nasdaq API."""
    info: dict[str, Any] = {
        "sector": "",
        "industry": "",
        "short_interest": 0,
        "days_to_cover": 0.0,
        "one_yr_target": 0.0,
    }
    hdrs = {"User-Agent": _UA_BROWSER, "Accept": "application/json"}
    try:
        r = client.get(
            f"https://api.nasdaq.com/api/quote/{symbol}/summary?assetclass=stocks",
            headers=hdrs,
            timeout=6.0,
        )
        if r.status_code == 200:
            sd = ((r.json() or {}).get("data") or {}).get("summaryData") or {}
            info["sector"] = str((sd.get("Sector") or {}).get("value") or "").strip()
            info["industry"] = str((sd.get("Industry") or {}).get("value") or "").strip()
            tgt_raw = str((sd.get("OneYrTarget") or {}).get("value") or "").replace("$", "").replace(",", "").strip()
            try:
                info["one_yr_target"] = float(tgt_raw)
            except ValueError:
                pass
    except Exception as exc:
        log.debug("Nasdaq summary failed for %s: %s", symbol, exc)

    try:
        r2 = client.get(
            f"https://api.nasdaq.com/api/quote/{symbol}/short-interest?assetclass=stocks",
            headers=hdrs,
            timeout=6.0,
        )
        if r2.status_code == 200:
            rows = (((r2.json() or {}).get("data") or {}).get("shortInterestTable") or {}).get("rows") or []
            if rows:
                top = rows[0]
                si_raw = str(top.get("interest") or "0").replace(",", "").strip()
                try:
                    info["short_interest"] = int(float(si_raw))
                except ValueError:
                    pass
                try:
                    info["days_to_cover"] = round(float(top.get("daysToCover") or 0.0), 2)
                except (ValueError, TypeError):
                    pass
    except Exception as exc:
        log.debug("Nasdaq short-interest failed for %s: %s", symbol, exc)
    return info


def compute_macro_sector_tailwind(
    symbol: str,
    sector: str,
    industry: str,
    macro: dict[str, Any],
) -> tuple[int, str]:
    """Map live cross-asset price signals (Oil, NatGas, Gold, 10Y Yield, VIX) to sector/ETF tailwind (-15..+15)."""
    sym = symbol.upper()
    sec = f"{sector} {industry}".lower()
    oil = float(macro.get("oil_change_pct") or 0.0)
    ng = float(macro.get("natgas_change_pct") or 0.0)
    gold = float(macro.get("gold_change_pct") or 0.0)
    tnx = float(macro.get("tnx_change_pct") or 0.0)
    vix = float(macro.get("vix") or 16.0)
    vix_chg = float(macro.get("vix_change_pct") or 0.0)

    # Direct inverse/leveraged commodity & vol ETFs
    if sym in ("GUSH", "USO", "XLE") or any(k in sec for k in ("oil", "energy", "petroleum", "marine transportation", "shipping", "tanker")):
        if oil >= 1.8:
            return 12, f"Oil tailwind ({oil:+.1f}%)"
        if oil <= -1.8:
            return -12, f"Oil headwind ({oil:+.1f}%)"
    if sym in ("DRIP",):
        if oil <= -1.8:
            return 12, f"Inverse Oil tailwind (CL {oil:+.1f}%)"
        if oil >= 1.8:
            return -12, f"Inverse Oil headwind (CL {oil:+.1f}%)"
    if sym in ("BOIL",):
        if ng >= 2.5:
            return 12, f"NatGas surge ({ng:+.1f}%)"
        if ng <= -2.5:
            return -12, f"NatGas drop ({ng:+.1f}%)"
    if sym in ("KOLD",):
        if ng <= -2.5:
            return 12, f"Inverse NatGas tailwind (NG {ng:+.1f}%)"
        if ng >= 2.5:
            return -12, f"Inverse NatGas headwind (NG {ng:+.1f}%)"
    if sym in ("SQQQ", "SOXS", "TZA", "UVXY"):
        if vix >= 22.0 or vix_chg >= 6.0 or tnx >= 2.5:
            return 12, f"Risk-off vol tailwind (VIX {vix:.1f})"
        if vix <= 15.0 and vix_chg <= -3.0:
            return -10, f"Calm VIX headwind ({vix:.1f})"
    if sym in ("TQQQ", "SOXL", "NVDA", "AMD") or any(k in sec for k in ("semiconductor", "technology", "software")):
        if tnx >= 2.5 or vix_chg >= 10.0:
            return -10, f"Rate/VIX pressure (10Y {tnx:+.1f}%, VIX {vix:.1f})"
        if tnx <= -1.8 and vix <= 19.0:
            return 10, f"Easing-yield tailwind (10Y {tnx:+.1f}%)"
    if any(k in sec for k in ("gold", "precious", "mining")):
        if gold >= 1.2:
            return 10, f"Gold rally ({gold:+.1f}%)"
        if gold <= -1.2:
            return -10, f"Gold drop ({gold:+.1f}%)"
    return 0, ""


def gather_ticker_intelligence(
    symbol: str,
    *,
    macro: dict[str, Any] | None = None,
    sec_by_symbol: dict[str, dict[str, Any]] | None = None,
    client: httpx.Client | None = None,
    ttl_seconds: int = 300,
) -> dict[str, Any]:
    """Assemble live real-world intelligence for one ticker (news + SEC 8-K + short interest + macro)."""
    sym = str(symbol or "").upper().strip()
    now = time.time()
    with _cache_lock:
        cached = _ticker_intel_cache.get(sym)
        if cached and (now - cached[0]) < ttl_seconds:
            return dict(cached[1])

    owns = client is None
    if owns:
        client = httpx.Client(timeout=10.0, follow_redirects=True)
    try:
        news_items = _fetch_ticker_news(client, sym)
        fundamentals = _fetch_nasdaq_fundamentals(client, sym)
    finally:
        if owns:
            client.close()

    news_score, top_headline = score_headline_text([n["title"] for n in news_items])
    sec_entry = (sec_by_symbol or {}).get(sym)
    sec_score = int(sec_entry["score"]) if sec_entry else 0
    sec_note = f"SEC 8-K ({sec_entry['summary']})" if sec_entry else ""

    macro_score, macro_note = compute_macro_sector_tailwind(
        sym, fundamentals.get("sector", ""), fundamentals.get("industry", ""), macro or {}
    )

    dtc = float(fundamentals.get("days_to_cover") or 0.0)
    squeeze_fuel = dtc >= 3.0

    # Composite real-data intelligence score (-40..+40) fed directly into Hayekian conviction!
    intel_score = max(-40, min(40, news_score + sec_score + macro_score))
    notes: list[str] = []
    if sec_note:
        notes.append(sec_note)
    if macro_note:
        notes.append(macro_note)
    if squeeze_fuel:
        notes.append(f"Short-Squeeze Fuel ({dtc:.1f}d to cover)")
    if top_headline:
        notes.append(f'News: "{top_headline[:75]}"')

    result = {
        "symbol": sym,
        "intel_score": intel_score,
        "news_score": news_score,
        "sec_score": sec_score,
        "macro_score": macro_score,
        "sector": fundamentals.get("sector") or "",
        "industry": fundamentals.get("industry") or "",
        "days_to_cover": dtc,
        "short_interest": int(fundamentals.get("short_interest") or 0),
        "squeeze_fuel": squeeze_fuel,
        "sec_8k": sec_entry,
        "headline": top_headline,
        "news_count": len(news_items),
        "summary": " · ".join(notes) if notes else "Clean tape (no adverse filings/news)",
    }
    with _cache_lock:
        _ticker_intel_cache[sym] = (now, result)
    return result


# =====================================================================
# AUSTRIAN CAUSAL GRAPH ENGINE (Event X -> Demographic Group Y -> Company Z)
# Mengerian Backward Imputation + Becker-Stigler Habit Parameters
# =====================================================================

_GENERAL_CAUSAL_RSS_URLS: tuple[str, ...] = (
    "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en",
    "https://news.google.com/rss/search?q=tariff+OR+FDA+OR+OPEC+OR+recall+OR+subsidy+OR+Fed+when:1d&hl=en-US&gl=US&ceid=US:en",
)

_AUSTRIAN_CAUSAL_RULES: tuple[dict[str, Any], ...] = (
    {
        "id": "energy_supply_shock",
        "event_type": "geopolitical/supply_shock",
        "patterns": (
            r"\b(crude|oil|wti|brent)\s+(surge|spike|jump|soar|rally|shock)\b",
            r"\b(opec\+?\s+cut|strait\s+of\s+hormuz|refinery\s+outage|pipeline\s+disrupt|fuel\s+supply\s+disrupt|lng\s+shortage|natural\s+gas\s+spike)\b",
        ),
        "polarity": 1,
        "urgency": "intraday",
        "immediacy": "intraday",
        "demographic_y": "Commuters, logistics fleets, rural households",
        "mechanism": "Higher transport shadow price; Mengerian backward imputation boosts domestic E&P and fleet-efficiency substitutes",
        "exposures": (
            ("XOM", 1, 58, "Domestic integrated energy beneficiary of fuel supply shock"),
            ("OXY", 1, 68, "High-beta domestic E&P producer repriced by crude spike"),
            ("DVN", 1, 64, "Domestic shale producer benefiting from higher energy shadow price"),
            ("EQT", 1, 60, "Domestic natural gas producer gaining from fuel disruption"),
            ("FRO", 1, 66, "Crude tanker rates surge on route/supply disruption"),
            ("STNG", 1, 62, "Refined product tanker exposure on regional fuel tightness"),
            ("AAL", -1, -55, "Airline margin compression from jet fuel shadow-price jump"),
            ("CCL", -1, -48, "Fuel-intensive travel operator squeezed by energy spike"),
        ),
    },
    {
        "id": "federal_tariff_import_restriction",
        "event_type": "regulatory/tariff",
        "patterns": (
            r"\b(tariff|tariffs|import\s+restriction|import\s+duty|trade\s+war|export\s+ban|customs\s+duty|buy\s+american|onshor)\b",
        ),
        "polarity": 1,
        "urgency": "intraday",
        "immediacy": "intraday",
        "demographic_y": "Price-sensitive retail consumers & domestic industrial buyers",
        "mechanism": "Imported first-order goods rise in price; backward imputation boosts domestic U.S. substitutes with high domestic revenue share",
        "exposures": (
            ("CLF", 1, 72, "Domestic steel producer directly advantaged by import tariffs"),
            ("NUE", 1, 65, "U.S. mini-mill steel substitute gaining domestic industrial share"),
            ("STLD", 1, 62, "U.S. domestic steel & recycling beneficiary of import curbs"),
            ("AA", 1, 58, "Domestic aluminum supply substitute under import duties"),
            ("MP", 1, 70, "U.S. rare-earth domestic producer boosted by import restrictions"),
            ("FSLR", 1, 64, "U.S. solar manufacturing substitute insulated from Asian tariffs"),
            ("INTC", 1, 54, "Domestic U.S. foundry beneficiary of semiconductor trade curbs"),
            ("BABA", -1, -60, "Cross-border Chinese e-commerce pressured by U.S. tariffs"),
            ("PDD", -1, -62, "Import-reliant cross-border discount retailer hit by duties"),
        ),
    },
    {
        "id": "consumer_safety_recall_or_fda_warning",
        "event_type": "regulatory/safety_recall",
        "patterns": (
            r"\b(fda\s+recall|safety\s+recall|nhtsa\s+recall|nhtsa\s+probe|nhtsa\s+investig|warning\s+letter|complete\s+response\s+letter|clinical\s+hold|product\s+recall|contamination\s+recall)\b",
        ),
        "polarity": -1,
        "urgency": "intraday",
        "immediacy": "intraday",
        "demographic_y": "Brand-loyal patients, parents, or vehicle owners",
        "mechanism": "Sharp trust update (T_ij,t+1 drop) triggers rapid substitution toward closest compliant competitor",
        "exposures": (
            ("TM", 1, 45, "Reliability-oriented auto substitute when competitor faces NHTSA recall"),
            ("JNJ", 1, 40, "Defensive healthcare substitute on competitor safety warning"),
        ),
    },
    {
        "id": "fda_approval_or_breakthrough",
        "event_type": "public_health/regulatory",
        "patterns": (
            r"\b(fda\s+approv|fda\s+clears|fda\s+grants|breakthrough\s+therapy|fast\s+track\s+designation|phase\s+3\s+(met|positive|success)|glp-1|obesity\s+drug)\b",
        ),
        "polarity": 1,
        "urgency": "intraday",
        "immediacy": "intraday",
        "demographic_y": "Patients, chronic-care households & healthcare payers",
        "mechanism": "Regulatory clearance unlocks pent-up first-order patient demand; backward imputation reprices issuer & clinical peers",
        "exposures": (
            ("LLY", 1, 56, "Leading metabolic/pharma beneficiary of FDA & GLP-1 demand wave"),
            ("NVO", 1, 52, "Metabolic care leader capturing chronic-care habit shift"),
            ("VKTX", 1, 64, "High-beta GLP-1 biotech beneficiary with squeeze potential"),
            ("HIMS", 1, 58, "Direct-to-consumer telehealth cohort benefiting from patient adoption"),
        ),
    },
    {
        "id": "fiscal_defense_grid_subsidy",
        "event_type": "fiscal/subsidy",
        "patterns": (
            r"\b(defense\s+contract|pentagon\s+award|military\s+aid|drone\s+contract|nuclear\s+power|small\s+modular\s+reactor|smr|data\s+center\s+power|grid\s+moderniz|chips\s+act|defense\s+spending)\b",
        ),
        "polarity": 1,
        "urgency": "intraday",
        "immediacy": "intraday",
        "demographic_y": "Federal procurement agencies, grid utilities & hyperscale operators",
        "mechanism": "Fiscal subsidy lowers shadow cost of higher-order defense/power capital goods; pulls forward vendor order books",
        "exposures": (
            ("PLTR", 1, 64, "Defense & intelligence software prime benefiting from federal spend"),
            ("AVAV", 1, 68, "Tactical unmanned systems supplier on defense procurement surge"),
            ("KTOS", 1, 62, "Defense drone/hypersonic contractor boosted by Pentagon awards"),
            ("CEG", 1, 60, "Nuclear baseload generator repriced by hyperscale power demand"),
            ("VST", 1, 64, "Merchant power producer benefiting from data-center grid tightness"),
            ("CCJ", 1, 58, "Uranium fuel higher-order input repriced by nuclear buildout"),
            ("VRT", 1, 62, "Thermal/power infrastructure supplier for AI data centers"),
        ),
    },
    {
        "id": "dovish_rates_or_cooling_inflation",
        "event_type": "macro/monetary",
        "patterns": (
            r"\b(rate\s+cut|fed\s+cuts|dovish\s+fed|cpi\s+cool|inflation\s+cool|disinflation|yields?\s+(plunge|tumble|drop\s+sharply))\b",
        ),
        "polarity": 1,
        "urgency": "intraday",
        "immediacy": "intraday",
        "demographic_y": "Homebuyers, rate-sensitive borrowers & growth capital allocators",
        "mechanism": "Lower time-preference discount rate expands valuation of higher-order capital goods and credit-sensitive cohorts",
        "exposures": (
            ("QQQ", 1, 55, "Long-duration tech index boosted by lower discount rate"),
            ("IWM", 1, 62, "Rate-sensitive small-cap cohort benefits sharply from easing"),
            ("SOFI", 1, 64, "Consumer lending/fintech demand expands as borrowing shadow price falls"),
            ("UPST", 1, 68, "High-beta AI credit origination platform sensitive to rate cuts"),
            ("DHI", 1, 58, "Homebuilder demand rises as mortgage shadow price drops"),
            ("COIN", 1, 60, "Liquidity-sensitive digital asset venue benefits from easing"),
        ),
    },
    {
        "id": "hawkish_rates_or_hot_inflation",
        "event_type": "macro/monetary",
        "patterns": (
            r"\b(rate\s+hike|hawkish\s+fed|hot\s+cpi|inflation\s+surge|inflation\s+reacceler|yield\s+spike|treasury\s+yields?\s+soar|stagflation)\b",
        ),
        "polarity": -1,
        "urgency": "intraday",
        "immediacy": "intraday",
        "demographic_y": "Rate-sensitive borrowers, discretionary households & growth equity holders",
        "mechanism": "Higher discount rate & tighter credit shadow price compress long-duration equities while favoring cash/hedges",
        "exposures": (
            ("SQQQ", 1, 60, "Inverse Nasdaq hedge benefits from yield-spike valuation compression"),
            ("GLD", 1, 50, "Inflation & monetary hedge bid on hot CPI print"),
            ("QQQ", -1, -55, "Long-duration tech compressed by jump in 10Y discount rate"),
            ("IWM", -1, -58, "Levered small-cap balance sheets pressured by higher rates"),
            ("UPST", -1, -64, "Credit origination volume contracts under higher borrowing costs"),
        ),
    },
    {
        "id": "crypto_or_safe_haven_flight",
        "event_type": "viral_media/monetary_hedge",
        "patterns": (
            r"\b(bitcoin\s+(surge|rally|breakout|record|etf)|crypto\s+(bill|clarity|rally)|stablecoin\s+bill)\b",
        ),
        "polarity": 1,
        "urgency": "intraday",
        "immediacy": "intraday",
        "demographic_y": "Retail & institutional digital-asset momentum cohorts",
        "mechanism": "Monetary-hedge and regulatory clarity shift drives rapid retail/institutional inflow into crypto-beta equities",
        "exposures": (
            ("COIN", 1, 70, "Primary U.S. crypto exchange volume surges with BTC momentum"),
            ("MSTR", 1, 72, "Levered Bitcoin treasury proxy amplified by BTC breakout"),
            ("MARA", 1, 66, "High-beta Bitcoin miner repriced on crypto rally"),
            ("CLSK", 1, 64, "Low-cost BTC miner with strong intraday beta"),
            ("HOOD", 1, 56, "Retail crypto & options flow rises during viral BTC surges"),
        ),
    },
)

_RECALL_COMPETITOR_MAP: dict[str, list[tuple[str, str]]] = {
    "TSLA": [("F", "Legacy/EV substitute on Tesla recall"), ("GM", "Domestic auto substitute on Tesla recall"), ("RIVN", "EV peer substitute")],
    "F": [("GM", "Domestic truck/auto substitute on Ford recall"), ("TM", "Reliability auto substitute")],
    "GM": [("F", "Domestic truck/auto substitute on GM recall"), ("TM", "Reliability auto substitute")],
    "BA": [("LMT", "Aerospace/defense substitute on Boeing safety setback"), ("RTX", "Aerospace supplier substitute")],
    "PFE": [("MRK", "Large-cap pharma substitute"), ("LLY", "Healthcare leader substitute")],
}

_TICKER_TOKEN_RE = re.compile(r"\$([A-Z]{1,5})\b|\(([A-Z]{1,5})\)")


def _make_event_key(source: str, headline: str) -> str:
    norm = re.sub(r"\s+", " ", f"{source}|{headline}".strip().lower())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:20]


def _extract_explicit_tickers(text: str) -> list[str]:
    found: list[str] = []
    skip = {"USD", "USA", "SEC", "FDA", "CEO", "CFO", "ETF", "IPO", "GDP", "CPI", "OPEC", "FED", "AI", "EV", "US", "UK"}
    for m in _TICKER_TOKEN_RE.finditer(text or ""):
        tok = (m.group(1) or m.group(2) or "").upper().strip()
        if tok and tok not in skip and tok not in found:
            found.append(tok)
    return found[:6]


def extract_causal_chain_llm(headline: str, *, timeout: float = 8.0) -> dict[str, Any] | None:
    """Optional local Qwen (qwen3:4b / configured local LLM) structured JSON entity extractor.

    Strictly restricted to structured JSON extraction (Event X -> Demographic Group Y -> Ticker Z).
    Returns None cleanly if no local LLM is running or output is not valid JSON.
    """
    text = str(headline or "").strip()
    if not text:
        return None
    base_url = (os.getenv("WALT_OLLAMA_URL") or os.getenv("OLLAMA_HOST") or "").strip().rstrip("/")
    model = (os.getenv("WALT_CAUSAL_LLM_MODEL") or os.getenv("OLLAMA_MODEL") or "qwen3:4b").strip()
    if not base_url:
        return None

    prompt = (
        "You are an Austrian-economics market analyst (Carl Menger backward imputation + "
        "Becker-Stigler demographic habits). Given this news/filing event, output ONLY valid JSON "
        "with keys: event_type, demographic_y, mechanism, immediacy ('intraday'|'multi_day'), "
        "polarity (-1|0|1), exposures (list of up to 4 objects with ticker, direction (-1|1), "
        "bias_score (-100..100), rationale). No markdown.\nEvent: " + text[:400]
    )
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(
                f"{base_url}/api/generate",
                json={"model": model, "prompt": prompt, "stream": False, "format": "json"},
            )
            if r.status_code != 200:
                return None
            raw = (r.json() or {}).get("response") or ""
            data = json.loads(raw)
            if not isinstance(data, dict) or not isinstance(data.get("exposures"), list):
                return None
            return data
    except Exception:
        return None


def analyze_causal_event(
    headline: str,
    *,
    source: str = "rss",
    explicit_symbols: list[str] | None = None,
    polarity_hint: int = 0,
    use_llm: bool = False,
) -> dict[str, Any] | None:
    """Map an observable Event X into Demographic Group Y -> Exposed Company Z edges."""
    text = str(headline or "").strip()
    if not text:
        return None
    low = text.lower()
    syms = [str(s).upper().strip() for s in (explicit_symbols or []) if str(s).strip()]
    for tok in _extract_explicit_tickers(text):
        if tok not in syms:
            syms.append(tok)

    matched_rule: dict[str, Any] | None = None
    for rule in _AUSTRIAN_CAUSAL_RULES:
        for pat in rule["patterns"]:
            if re.search(pat, low):
                matched_rule = rule
                break
        if matched_rule:
            break

    llm_data = extract_causal_chain_llm(text) if use_llm else None

    if not matched_rule and not llm_data and not syms:
        return None

    event_type = (
        (llm_data or {}).get("event_type")
        or (matched_rule["event_type"] if matched_rule else "catalyst/company_event")
    )
    demographic_y = (
        (llm_data or {}).get("demographic_y")
        or (matched_rule["demographic_y"] if matched_rule else "Active market participants & product customers")
    )
    mechanism = (
        (llm_data or {}).get("mechanism")
        or (matched_rule["mechanism"] if matched_rule else "Direct company catalyst reprices consumer/investor valuation")
    )
    immediacy = str((llm_data or {}).get("immediacy") or (matched_rule["immediacy"] if matched_rule else "intraday"))
    pol = int((llm_data or {}).get("polarity") or (matched_rule["polarity"] if matched_rule else polarity_hint or 0))
    if pol == 0:
        h_score, _ = score_headline_text([text])
        pol = 1 if h_score > 0 else (-1 if h_score < 0 else 0)

    edges: dict[str, dict[str, Any]] = {}

    # 1. Deterministic Austrian causal rules
    if matched_rule:
        for ticker_z, direction, bias_score, rationale in matched_rule["exposures"]:
            edges[ticker_z] = {
                "ticker_z": ticker_z,
                "demographic_y": demographic_y,
                "direction": direction,
                "exposure_weight": round(abs(bias_score) / 100.0, 2),
                "causal_bias_score": max(-100, min(100, int(bias_score))),
                "rationale": rationale,
            }

    # 2. Explicit tickers mentioned in headline/8-K + recall substitution mapping
    is_recall = bool(matched_rule and matched_rule["id"] == "consumer_safety_recall_or_fda_warning")
    for sym in syms:
        if is_recall:
            edges[sym] = {
                "ticker_z": sym,
                "demographic_y": demographic_y,
                "direction": -1,
                "exposure_weight": 0.80,
                "causal_bias_score": -76,
                "rationale": f"Direct trust drop from safety/regulatory recall: {text[:120]}",
            }
            for comp_sym, comp_reason in _RECALL_COMPETITOR_MAP.get(sym, []):
                edges[comp_sym] = {
                    "ticker_z": comp_sym,
                    "demographic_y": demographic_y,
                    "direction": 1,
                    "exposure_weight": 0.65,
                    "causal_bias_score": 62,
                    "rationale": comp_reason,
                }
        else:
            direct_dir = 1 if pol >= 0 else -1
            direct_bias = 68 if direct_dir > 0 else -68
            if pol == 0:
                direct_bias = 32
            edges[sym] = {
                "ticker_z": sym,
                "demographic_y": demographic_y,
                "direction": direct_dir,
                "exposure_weight": round(abs(direct_bias) / 100.0, 2),
                "causal_bias_score": direct_bias,
                "rationale": f"Direct catalyst ({event_type}): {text[:140]}",
            }

    # 3. Optional local LLM extracted exposures (bounded, merged cleanly)
    if llm_data:
        for exp in (llm_data.get("exposures") or [])[:5]:
            if not isinstance(exp, dict):
                continue
            tz = re.sub(r"[^A-Z0-9.-]", "", str(exp.get("ticker") or "").upper())[:8]
            if not tz or len(tz) > 5:
                continue
            bs = max(-100, min(100, int(exp.get("bias_score") or 0)))
            if bs == 0:
                continue
            d = 1 if int(exp.get("direction") or (1 if bs > 0 else -1)) >= 0 else -1
            if tz not in edges:
                edges[tz] = {
                    "ticker_z": tz,
                    "demographic_y": demographic_y,
                    "direction": d,
                    "exposure_weight": round(abs(bs) / 100.0, 2),
                    "causal_bias_score": bs,
                    "rationale": str(exp.get("rationale") or mechanism)[:240],
                }

    if not edges:
        return None

    return {
        "event_key": _make_event_key(source, text),
        "event_type": str(event_type)[:40],
        "headline": text[:300],
        "source": str(source)[:80],
        "polarity": pol,
        "urgency": "intraday" if immediacy == "intraday" else "swing",
        "demographic_group": str(demographic_y)[:160],
        "mechanism": str(mechanism)[:300],
        "immediacy": immediacy[:40],
        "edges": list(edges.values()),
    }


def ingest_causal_event(
    conn: sqlite3.Connection,
    headline: str,
    *,
    source: str = "rss",
    explicit_symbols: list[str] | None = None,
    polarity_hint: int = 0,
    ttl_hours: float = 18.0,
    use_llm: bool = False,
) -> dict[str, Any] | None:
    """Parse Event X -> Group Y -> Company Z and persist into SQLite causal graph."""
    from trading import store as trading_store

    parsed = analyze_causal_event(
        headline,
        source=source,
        explicit_symbols=explicit_symbols,
        polarity_hint=polarity_hint,
        use_llm=use_llm,
    )
    if not parsed:
        return None

    expires_at = (
        datetime.now(timezone.utc) + timedelta(hours=max(1.0, float(ttl_hours)))
    ).isoformat(timespec="seconds")

    trading_store.upsert_causal_event(
        conn,
        {
            "event_key": parsed["event_key"],
            "event_type": parsed["event_type"],
            "headline": parsed["headline"],
            "source": parsed["source"],
            "polarity": parsed["polarity"],
            "urgency": parsed["urgency"],
            "demographic_group": parsed["demographic_group"],
            "mechanism": parsed["mechanism"],
            "immediacy": parsed["immediacy"],
            "raw_json": json.dumps(parsed, default=str)[:4000],
        },
    )
    for edge in parsed["edges"]:
        trading_store.upsert_causal_edge(
            conn,
            {
                **edge,
                "event_key": parsed["event_key"],
                "expires_at": expires_at,
            },
        )
    return parsed


def _fetch_general_causal_rss(client: httpx.Client, limit: int = 20) -> list[str]:
    headlines: list[str] = []
    seen: set[str] = set()
    for url in _GENERAL_CAUSAL_RSS_URLS:
        try:
            r = client.get(url, headers={"User-Agent": _USER_AGENT}, timeout=8.0)
            if r.status_code != 200:
                continue
            root = ET.fromstring(r.text)
            for item in root.findall(".//item")[:limit]:
                title = (item.findtext("title") or "").strip()
                if title and title not in seen:
                    seen.add(title)
                    headlines.append(title)
        except Exception:
            continue
    return headlines[:limit]


def refresh_causal_graph(
    conn: sqlite3.Connection,
    *,
    macro: dict[str, Any] | None = None,
    sec_8k: dict[str, dict[str, Any]] | None = None,
    headlines: list[str] | None = None,
    use_llm: bool = False,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Ingest live macro moves, SEC Form 8-K filings, and RSS news into the Austrian Causal Graph."""
    events_ingested = 0
    edges_created = 0

    macro_data = macro
    sec_data = sec_8k
    rss_headlines = list(headlines) if headlines is not None else None

    if macro_data is None or sec_data is None or rss_headlines is None:
        owns = client is None
        if owns:
            client = httpx.Client(timeout=10.0, follow_redirects=True)
        try:
            if macro_data is None:
                macro_data = fetch_macro_regime(client=client)
            if sec_data is None:
                sec_data = fetch_recent_sec_8k(client=client, days=2, limit=25)
            if rss_headlines is None:
                rss_headlines = _fetch_general_causal_rss(client, limit=20)
        finally:
            if owns:
                client.close()

    # 1. Macro tape triggers (^VIX, CL=F, NG=F, ^TNX, BTC-USD)
    assets = (macro_data or {}).get("assets") or {}
    oil_chg = float((assets.get("CL=F") or {}).get("change_pct") or 0.0)
    gas_chg = float((assets.get("NG=F") or {}).get("change_pct") or 0.0)
    tnx_chg = float((assets.get("^TNX") or {}).get("change_pct") or 0.0)
    btc_chg = float((assets.get("BTC-USD") or {}).get("change_pct") or 0.0)
    vix_lvl = float((assets.get("^VIX") or {}).get("price") or 0.0)

    macro_events: list[tuple[str, int]] = []
    if oil_chg >= 2.2 or gas_chg >= 3.5:
        macro_events.append((f"Crude oil surge ({oil_chg:+.1f}%) / natural gas spike ({gas_chg:+.1f}%) energy supply shock", 1))
    if tnx_chg >= 2.5:
        macro_events.append((f"10-year Treasury yield spike ({tnx_chg:+.1f}%) hawkish rate pressure", -1))
    elif tnx_chg <= -2.5:
        macro_events.append((f"10-year Treasury yields plunge ({tnx_chg:+.1f}%) dovish rate cut tailwind", 1))
    if btc_chg >= 3.5:
        macro_events.append((f"Bitcoin surge ({btc_chg:+.1f}%) crypto rally momentum", 1))
    if vix_lvl >= 24.0:
        macro_events.append((f"Elevated VIX ({vix_lvl:.1f}) inflation and macro volatility shock", -1))

    for text, pol in macro_events:
        res = ingest_causal_event(conn, text, source="macro_tape", polarity_hint=pol, ttl_hours=12.0, use_llm=False)
        if res:
            events_ingested += 1
            edges_created += len(res.get("edges") or [])

    # 2. SEC EDGAR Form 8-K filings
    for sym, entry in (sec_data or {}).items():
        summary = str((entry or {}).get("summary") or "Form 8-K Material Event")
        score = int((entry or {}).get("score") or 0)
        pol = 1 if score > 0 else (-1 if score < 0 else 0)
        res = ingest_causal_event(
            conn,
            f"SEC Form 8-K ({sym}): {summary}",
            source="sec_8k",
            explicit_symbols=[sym],
            polarity_hint=pol,
            ttl_hours=24.0,
            use_llm=use_llm,
        )
        if res:
            events_ingested += 1
            edges_created += len(res.get("edges") or [])

    # 3. RSS news catalysts
    for title in (rss_headlines or [])[:25]:
        res = ingest_causal_event(conn, title, source="news_rss", ttl_hours=18.0, use_llm=use_llm)
        if res:
            events_ingested += 1
            edges_created += len(res.get("edges") or [])

    conn.commit()
    return {
        "events_ingested": events_ingested,
        "edges_created": edges_created,
        "macro_regime": (macro_data or {}).get("regime") or "UNKNOWN",
    }


def get_causal_bias(conn: sqlite3.Connection | None, symbol: str) -> dict[str, Any]:
    """Return Austrian Causal Graph bias (-100..+100) and bounded thesis modifier (-25..+25)."""
    sym = str(symbol or "").upper().strip()
    empty = {
        "symbol": sym,
        "causal_bias_score": 0,
        "bounded_modifier": 0,
        "demographic_y": "",
        "rationale": "",
        "event_count": 0,
        "events": [],
    }
    if conn is None or not sym:
        return empty

    from trading import store as trading_store

    edges = trading_store.query_causal_edges_for_symbol(conn, sym)
    if not edges:
        return empty

    raw_sum = sum(int(e.get("causal_bias_score") or 0) for e in edges)
    causal_score = max(-100, min(100, raw_sum))
    # Bounded conviction modifier (+/-25 pts max) per blueprint Phase 3
    bounded_mod = max(-25, min(25, int(round(causal_score * 0.25))))
    top = edges[0]
    return {
        "symbol": sym,
        "causal_bias_score": causal_score,
        "bounded_modifier": bounded_mod,
        "demographic_y": str(top.get("demographic_y") or ""),
        "rationale": str(top.get("rationale") or top.get("mechanism") or ""),
        "event_count": len(edges),
        "events": edges[:5],
    }
