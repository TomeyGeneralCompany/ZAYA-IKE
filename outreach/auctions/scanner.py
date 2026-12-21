"""Live Property Auction Scanner — All 83 Michigan Counties (Manistee Primary),
$1 / No-Minimum Re-Offer Hunter & Zero-Interest / Overlooked-Lot Detector.
"""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import re
import threading
from typing import Any, Callable
from urllib.parse import urlsplit

from auctions import store as auction_store
from auctions.michigan import ALL_MICHIGAN_COUNTIES, PRIMARY_COUNTY, detect_michigan_county, normalize_county


def _next_annual_date(month: int, day: int, *, today: date | None = None) -> str:
    t = today or date.today()
    cand = date(t.year, month, day)
    if cand < t:
        cand = date(t.year + 1, month, day)
    return cand.isoformat()


def _lot_key(prefix: str, *parts: str) -> str:
    raw = "|".join(str(p or "").strip().lower() for p in parts)
    return f"{prefix}:{hashlib.sha256(raw.encode()).hexdigest()[:16]}"


def _parse_money(text: str) -> float:
    m = re.search(r"\$\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*([km])?\b", text or "", re.IGNORECASE)
    if not m:
        return 0.0
    val = float(m.group(1).replace(",", ""))
    suf = (m.group(2) or "").lower()
    if suf == "k":
        val *= 1_000.0
    elif suf == "m":
        val *= 1_000_000.0
    return round(val, 2)


def _parse_acres(text: str) -> float:
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(?:acres?|ac\.?)\b", text or "", re.IGNORECASE)
    return float(m.group(1)) if m else 0.0


def _extract_date(text: str) -> str:
    m = re.search(
        r"\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+20\d{2}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/20\d{2})\b",
        text or "",
        re.IGNORECASE,
    )
    return m.group(1) if m else ""


def _parse_bid_and_watcher_counts(text: str) -> tuple[int, int]:
    """Extract bid count and watcher/view count signals from listing snippets."""
    low = (text or "").lower()
    bids = 0
    watchers = 0
    if any(p in low for p in ("0 bids", "no bids", "zero bids", "unsold", "no-minimum", "no minimum")):
        bids = 0
    else:
        bm = re.search(r"\b(\d{1,3})\s+bids?\b", low)
        if bm:
            bids = int(bm.group(1))
    wm = re.search(r"\b(\d{1,4})\s+(?:watchers?|watching|views?|interested)\b", low)
    if wm:
        watchers = int(wm.group(1))
    return bids, watchers


def seed_michigan_auction_portals(conn, *, today: date | None = None) -> dict[str, int]:
    """Seed Manistee (Primary) + Statewide Michigan $1 / No-Minimum & Land Bank portals."""
    t = today or date.today()
    aug_primary = _next_annual_date(8, 15, today=t)
    nov_reoffer = _next_annual_date(11, 1, today=t)
    dnr_sale = _next_annual_date(9, 10, today=t)

    portals = [
        {
            "lot_key": "portal:mi-tax-sale-manistee-reoffer",
            "title": "Manistee County No-Minimum / $1-$100 Tax Foreclosure Re-Offer Auction (Primary)",
            "county": PRIMARY_COUNTY,
            "state": "MI",
            "property_type": "dilapidated_fixer",
            "auction_type": "dollar_reoffer",
            "source": "tax-sale.info",
            "url": "https://www.tax-sale.info/",
            "opening_bid": 100.0,
            "current_bid": 100.0,
            "bid_count": 0,
            "watcher_count": 0,
            "interest_level": "ghost",
            "is_dollar_auction": 1,
            "condition_notes": "Unsold Fall re-offer lots & dilapidated structures — no minimum reserve.",
            "auction_date": nov_reoffer,
            "registration_due": _next_annual_date(10, 20, today=t),
            "summary": "Primary target: Fall second-round no-minimum-bid auction for unsold Manistee County tax-foreclosed houses & vacant parcels.",
        },
        {
            "lot_key": "portal:mi-tax-sale-manistee-primary",
            "title": "Manistee County Tax Foreclosure Auction (Summer Primary — Minimum Bid)",
            "county": PRIMARY_COUNTY,
            "state": "MI",
            "property_type": "single_family",
            "auction_type": "tax_foreclosure",
            "source": "tax-sale.info",
            "url": "https://www.tax-sale.info/",
            "opening_bid": 1500.0,
            "current_bid": 1500.0,
            "bid_count": 0,
            "watcher_count": 2,
            "interest_level": "ghost",
            "auction_date": aug_primary,
            "registration_due": _next_annual_date(8, 5, today=t),
            "summary": "Official Manistee County Treasurer summer tax-foreclosed parcels. Anything unsold rolls into the Fall no-minimum re-offer!",
        },
        {
            "lot_key": "portal:mi-statewide-dollar-reoffer",
            "title": "Michigan Statewide 83-County No-Minimum & $1-$100 Tax Re-Offer Auctions",
            "county": "Michigan",
            "state": "MI",
            "property_type": "dilapidated_fixer",
            "auction_type": "dollar_reoffer",
            "source": "tax-sale.info",
            "url": "https://www.tax-sale.info/",
            "opening_bid": 1.0,
            "current_bid": 1.0,
            "bid_count": 0,
            "watcher_count": 1,
            "interest_level": "ghost",
            "is_dollar_auction": 1,
            "condition_notes": "Overlooked rural & urban Michigan leftovers starting as low as $1-$100.",
            "auction_date": nov_reoffer,
            "summary": "Covers participating Michigan counties statewide on Tax-Sale.info — filter for 0-bid leftover houses and vacant lots.",
        },
        {
            "lot_key": "portal:mi-land-banks-dollar",
            "title": "Michigan Association of Land Banks — $1 to $500 Dilapidated & Side-Lot Sales",
            "county": "Michigan",
            "state": "MI",
            "property_type": "dilapidated_fixer",
            "auction_type": "dollar_reoffer",
            "source": "milandbanks.org",
            "url": "https://www.milandbanks.org/",
            "opening_bid": 1.0,
            "current_bid": 1.0,
            "bid_count": 0,
            "watcher_count": 0,
            "interest_level": "ghost",
            "is_dollar_auction": 1,
            "condition_notes": "County Land Bank fixer-uppers, distressed structures & $1-$500 vacant parcels across Michigan.",
            "summary": "Direct county land bank portals across Michigan (Genesee, Muskegon, Saginaw, Kalamazoo, Jackson, Upper Peninsula & rural counties).",
        },
        {
            "lot_key": "portal:mi-bid4assets-dollar",
            "title": "Bid4Assets — Michigan $1 No-Reserve Tax Deed & Rural Dirt Auctions",
            "county": "Michigan",
            "state": "MI",
            "property_type": "vacant_land",
            "auction_type": "dollar_reoffer",
            "source": "bid4assets.com",
            "url": "https://www.bid4assets.com/michigan",
            "opening_bid": 1.0,
            "current_bid": 1.0,
            "bid_count": 0,
            "watcher_count": 1,
            "interest_level": "ghost",
            "is_dollar_auction": 1,
            "condition_notes": "$1 minimum no-reserve online auctions; sort by 0 bids to catch overlooked lots.",
            "summary": "Online Michigan tax-deed & no-reserve land auctions — great for sorting by zero bids.",
        },
        {
            "lot_key": "portal:mi-dnr-land-auctions",
            "title": "Michigan DNR Surplus Public Land & Unsold Direct-Purchase Lots",
            "county": "Michigan",
            "state": "MI",
            "property_type": "acreage",
            "auction_type": "government_land",
            "source": "michigan.gov/dnr",
            "url": "https://www.michigan.gov/dnr/managing-resources/real-estate/land-sales",
            "opening_bid": 250.0,
            "current_bid": 250.0,
            "bid_count": 0,
            "watcher_count": 1,
            "interest_level": "ghost",
            "is_dollar_auction": 1,
            "auction_date": dnr_sale,
            "summary": "State of Michigan DNR surplus land auctions + over-the-counter unsold parcel lists across Northern MI & UP.",
        },
        {
            "lot_key": "portal:manistee-sheriff-sales",
            "title": "Manistee County Sheriff Mortgage Foreclosure Sales (Courthouse Steps)",
            "county": PRIMARY_COUNTY,
            "state": "MI",
            "property_type": "single_family",
            "auction_type": "sheriff_sale",
            "source": "manisteecountymi.gov",
            "url": "https://www.manisteecountymi.gov/",
            "opening_bid": 25000.0,
            "current_bid": 25000.0,
            "bid_count": 0,
            "watcher_count": 3,
            "interest_level": "low",
            "summary": "Scheduled mortgage foreclosure auctions at Manistee County Courthouse. Check statutory redemption & senior liens.",
        },
    ]

    found = 0
    new_n = 0
    for item in portals:
        _, is_new = auction_store.upsert_lot(conn, item)
        found += 1
        new_n += int(is_new)
    return {"found": found, "new": new_n}


def _default_search_fn(query: str, max_results: int = 6) -> list[dict[str, str]]:
    """Use El Grande's existing multi-search helper if available, else return empty safely."""
    try:
        import httpx
        from acquisitions import scanner as acq_scanner
        with httpx.Client(timeout=14.0) as cli:
            return list(acq_scanner._search_web_multi(cli, query, max_results=max_results))
    except Exception:
        return []


def _infer_property_type(blob: str) -> str:
    low = blob.lower()
    if any(k in low for k in ("dilapidated", "fixer", "as-is", "as is", "handyman", "needs work", "distressed", "blight", "demo")):
        return "dilapidated_fixer"
    if any(k in low for k in ("duplex", "triplex", "fourplex", "multi-family", "multifamily", "apartment")):
        return "multi_family"
    if any(k in low for k in ("commercial", "warehouse", "retail", "storefront", "industrial")):
        return "commercial"
    if any(k in low for k in ("lakefront", "waterfront", "riverfront", "frontage")):
        return "lakefront"
    if any(k in low for k in ("acres", "acreage", "hunting land", "timber", "wooded lot")):
        return "acreage"
    if any(k in low for k in ("vacant land", "vacant lot", "building lot", "parcel", "side lot")):
        return "vacant_land"
    return "single_family"


def _infer_auction_type(blob: str, host: str) -> str:
    low = f"{blob} {host}".lower()
    if any(k in low for k in ("$1 ", "1 dollar", "no minimum", "no-minimum", "re-offer", "reoffer", "leftover", "land bank", "no reserve")):
        return "dollar_reoffer"
    if "tax-sale" in low or "tax foreclosure" in low or "tax deed" in low or "treasurer" in low:
        return "tax_foreclosure"
    if "hud" in low:
        return "hud_foreclosure"
    if "sheriff" in low:
        return "sheriff_sale"
    if "dnr" in low or "govdeals" in low or "gsa" in low:
        return "government_land"
    return "bank_auction"


def build_county_queries(county: str, *, dollar_focus: bool = True) -> list[str]:
    """Build targeted search queries for any of the 83 Michigan counties (or statewide)."""
    is_statewide = county.lower() in ("all", "all_michigan", "michigan", "")
    loc = "Michigan" if is_statewide else f'"{normalize_county(county)} County" Michigan'
    if dollar_focus:
        return [
            f'site:tax-sale.info {loc} ("no minimum" OR "re-offer" OR "$100" OR "$1" OR "unsold")',
            f'site:bid4assets.com {loc} ("$1" OR "no reserve" OR "0 bids" OR "tax")',
            f'{loc} ("$1" OR "$50" OR "$100" OR "no minimum") ("property auction" OR "tax foreclosure" OR "land bank")',
            f'{loc} ("land bank" OR "county treasurer") ("unsold" OR "leftover" OR "vacant lot" OR "fixer" OR "side lot")',
            f'site:govdeals.com {loc} ("real estate" OR "parcel" OR "vacant lot" OR "house")',
        ]
    return [
        f'site:tax-sale.info {loc}',
        f'site:bid4assets.com {loc} (real estate OR tax OR land)',
        f'site:auction.com {loc} foreclosure',
        f'site:govdeals.com {loc} ("real estate" OR "vacant land" OR "house" OR "parcel")',
        f'("property auction" OR "tax foreclosure auction" OR "sheriff sale") {loc}',
    ]


def scan_property_auctions(
    conn,
    *,
    county: str | None = None,
    counties: list[str] | None = None,
    dollar_focus: bool | None = None,
    max_bid_budget: float | None = None,
    max_per_query: int = 6,
    search_fn: Callable[[str, int], list[dict[str, str]]] | None = None,
) -> dict[str, Any]:
    """Seed portals and run live web discovery for selected Michigan county (or counties)."""
    started = datetime.now().isoformat(timespec="seconds")
    seed_res = seed_michigan_auction_portals(conn)

    if county:
        target_list = [county.strip()]
    elif counties:
        target_list = [c.strip() for c in counties if c.strip()]
    else:
        sel = auction_store.get_setting(conn, "selected_county", PRIMARY_COUNTY).strip()
        target_list = [sel or PRIMARY_COUNTY]

    dfocus = dollar_focus if dollar_focus is not None else (
        auction_store.get_setting(conn, "dollar_focus", "1") == "1"
    )
    budget = max_bid_budget if max_bid_budget is not None else float(
        auction_store.get_setting(conn, "max_bid_budget", "500" if dfocus else "75000") or ("500" if dfocus else "75000")
    )

    queries: list[str] = []
    for c in target_list[:3]:
        queries.extend(build_county_queries(c, dollar_focus=dfocus))
    queries = queries[:8]

    fn = search_fn or _default_search_fn
    found = seed_res["found"]
    new_n = seed_res["new"]
    seen_urls: set[str] = set()
    fallback_county = target_list[0] if (len(target_list) == 1 and target_list[0].lower() not in ("all", "all_michigan", "michigan")) else "Michigan"

    for q in queries:
        try:
            hits = fn(q, max_per_query) or []
        except Exception:
            hits = []
        for h in hits:
            url = str(h.get("url") or "").strip()
            title = str(h.get("title") or "").strip()
            snippet = str(h.get("snippet") or "").strip()
            if not url or not title or url in seen_urls:
                continue
            seen_urls.add(url)
            host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
            blob = f"{title} {snippet}"
            bid = _parse_money(blob)
            if budget > 0 and bid > max(budget * 2.0, 25000.0):
                continue
            bid_cnt, watch_cnt = _parse_bid_and_watcher_counts(blob)
            matched_county = detect_michigan_county(blob, fallback=fallback_county)
            lot = {
                "lot_key": _lot_key("prop", url, title),
                "title": title[:180],
                "county": matched_county,
                "state": "MI",
                "property_type": _infer_property_type(blob),
                "auction_type": _infer_auction_type(blob, host),
                "source": host or "web",
                "url": url,
                "opening_bid": bid,
                "current_bid": bid,
                "bid_count": bid_cnt,
                "watcher_count": watch_cnt,
                "acres": _parse_acres(blob),
                "auction_date": _extract_date(blob),
                "summary": snippet[:500],
            }
            _, is_new = auction_store.upsert_lot(conn, lot)
            found += 1
            new_n += int(is_new)

    label = ", ".join(target_list[:3])
    mode_lbl = "$1 / No-Min Focus" if dfocus else "All Property Auctions"
    auction_store.record_run(
        conn,
        kind="property_scan",
        found_count=found,
        new_count=new_n,
        detail=f"Scanned {label} ({mode_lbl}; budget ${budget:,.0f})",
        started_at=started,
    )
    return {"found": found, "new": new_n, "county": label, "dollar_focus": dfocus}


_autopilot_started = False
_autopilot_lock = threading.Lock()
_stop_event = threading.Event()


def start_auction_autopilot_thread(*, interval_s: float = 3600.0) -> None:
    """Start quiet background daemon thread that scans property auctions when autopilot is enabled."""
    global _autopilot_started
    with _autopilot_lock:
        if _autopilot_started:
            return
        _autopilot_started = True

    def _loop() -> None:
        while not _stop_event.is_set():
            try:
                with auction_store.connect() as conn:
                    enabled = auction_store.get_setting(conn, "autopilot_enabled", "0") == "1"
                    if enabled:
                        scan_property_auctions(conn)
            except Exception:
                pass
            _stop_event.wait(max(60.0, float(interval_s)))

    t = threading.Thread(target=_loop, name="el-grande-property-auctions", daemon=True)
    t.start()
