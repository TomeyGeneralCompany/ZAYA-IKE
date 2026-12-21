"""Live automated scanners for Public Bids, Distressed Real Estate, Rural/Rehab Grants & Government Surplus."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import os
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from acquisitions import scanner as acq_scanner, store as acq_store
from command import store as cmd_store
from core.logbook import get_logger

log = get_logger(__name__)

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_BID_KEYWORDS = (
    "property maintenance, grounds, snow removal, hauling, repair, "
    "general contracting, janitorial, supplies, equipment, landscaping, demolition"
)
DEFAULT_BID_REGIONS = "Manistee County, Northern Michigan, Michigan"
DEFAULT_DISTRESSED_COUNTIES = "Manistee County, Mason County, Benzie County, Wexford County, Lake County"
DEFAULT_SURPLUS_KEYWORDS = "pickup truck, utility trailer, generator, tools, skid steer, snow plow, mower, real estate"

_MONEY_RE = re.compile(r"\$\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+(?:\.[0-9]+)?\s*[mk]\b)", re.I)
_DATE_RE = re.compile(
    r"\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+20\d{2}|"
    r"20\d{2}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/20\d{2})\b",
    re.I,
)


def _key(prefix: str, url: str, title: str) -> str:
    raw = (url.strip().lower() if url else "") + "|" + re.sub(r"\s+", " ", title.strip().lower())
    return f"{prefix}:{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]}"


def _split_csv(raw: str, fallback: str) -> list[str]:
    text = (raw or "").strip() or fallback
    return [x.strip() for x in re.split(r"[,;\n]+", text) if x.strip()]


def _parse_money(text: str) -> int:
    m = _MONEY_RE.search(str(text or ""))
    if not m:
        return 0
    s = m.group(1).lower().replace(",", "").strip()
    mult = 1
    if s.endswith("m"):
        mult = 1_000_000
        s = s[:-1].strip()
    elif s.endswith("k"):
        mult = 1_000
        s = s[:-1].strip()
    try:
        return int(round(float(s) * mult))
    except ValueError:
        return 0


def _extract_date(text: str) -> str:
    m = _DATE_RE.search(str(text or ""))
    return m.group(1).strip() if m else ""


# =====================================================================
# 1. PUBLIC BIDS & MUNICIPAL RFP HUNTER
# =====================================================================

def score_bid_fit(text: str, keywords: list[str], regions: list[str]) -> tuple[int, list[str]]:
    low = str(text or "").lower()
    score = 30
    matched: list[str] = []
    for kw in keywords:
        k = kw.lower().strip()
        if k and k in low:
            score += 12
            if kw not in matched:
                matched.append(kw)
    if any(t in low for t in ("rfp", "rfq", "ifb", "invitation to bid", "request for proposal", "solicitation", "bid notice")):
        score += 15
    if any(r.lower() in low for r in regions):
        score += 15
    if any(loc in low for loc in ("manistee", "ludington", "cadillac", "benzie", "huron-manistee", "traverse")):
        score += 15
    return min(100, score), matched[:6]


def _scan_sam_gov_api(client: httpx.Client, keywords: list[str], *, limit: int = 10) -> list[dict[str, Any]]:
    api_key = os.environ.get("CMD_SAM_API_KEY", "").strip()
    if not api_key:
        return []
    today = date.today()
    posted_from = (today - timedelta(days=30)).strftime("%m/%d/%Y")
    posted_to = today.strftime("%m/%d/%Y")
    out: list[dict[str, Any]] = []
    try:
        r = client.get(
            "https://api.sam.gov/opportunities/v2/search",
            params={
                "api_key": api_key,
                "postedFrom": posted_from,
                "postedTo": posted_to,
                "state": "MI",
                "limit": str(limit),
            },
            headers={"User-Agent": _UA},
            timeout=12.0,
        )
        if r.status_code != 200:
            return out
        for opp in (r.json() or {}).get("opportunitiesData") or []:
            title = str(opp.get("title") or "").strip()
            notice_id = str(opp.get("noticeId") or "").strip()
            if not title:
                continue
            url = str(opp.get("uiLink") or (f"https://sam.gov/opp/{notice_id}/view" if notice_id else ""))
            agency = str(opp.get("fullParentPathName") or opp.get("department") or "Federal Agency")
            due = str(opp.get("responseDeadLine") or "")[:10]
            blob = f"{title} {agency} {opp.get('type', '')}"
            fit, matched = score_bid_fit(blob, keywords, ["Michigan", "Manistee"])
            out.append({
                "bid_key": _key("sam", url, title),
                "title": title,
                "agency": agency[:150],
                "jurisdiction": "Federal (Michigan)",
                "source": "sam.gov-api",
                "url": url,
                "due_date": due,
                "estimated_value": "",
                "fit_score": fit,
                "matched_keywords": ", ".join(matched),
                "summary": f"{opp.get('type') or 'Solicitation'} · NAICS {opp.get('naicsCode') or '—'} · Posted {opp.get('postedDate') or ''}",
            })
    except Exception as exc:
        log.debug("SAM.gov API scan skipped: %s", exc)
    return out


def scan_public_bids(conn, *, max_queries: int = 5, max_per_query: int = 6, client: httpx.Client | None = None) -> dict[str, Any]:
    """Scan local Michigan/Manistee municipal RFPs, Michigan SIGMA VSS, and federal SAM.gov solicitations."""
    started = datetime.now().isoformat(timespec="seconds")
    keywords = _split_csv(os.environ.get("CMD_BID_KEYWORDS", ""), DEFAULT_BID_KEYWORDS)
    regions = _split_csv(os.environ.get("CMD_BID_REGIONS", ""), DEFAULT_BID_REGIONS)
    primary_region = regions[0] if regions else "Manistee County"
    kw_top = " OR ".join(f'"{k}"' for k in keywords[:4])

    queries = [
        f'("RFP" OR "Invitation to Bid" OR "Request for Proposal") ("Manistee" OR "Manistee County" OR "City of Manistee") ({kw_top})',
        f'site:michigan.gov ("RFP" OR "bid" OR "SIGMA" OR "solicitation") ({kw_top})',
        f'site:sam.gov ("Michigan" OR "Manistee" OR "Huron-Manistee" OR "Coast Guard") ({kw_top})',
        f'("request for bids" OR "sealed bids" OR "RFP") ("{primary_region}" OR "Northern Michigan" OR "Mason County" OR "Benzie County")',
        f'("bid opportunities" OR "current bids") ("Manistee" OR "Ludington" OR "Cadillac" OR "Traverse City") Michigan',
    ][:max(1, int(max_queries))]

    owns = client is None
    cli = client or httpx.Client(timeout=14.0)
    found = 0
    new_n = 0
    try:
        # 1. SAM.gov official API if configured
        for item in _scan_sam_gov_api(cli, keywords):
            _, is_new = cmd_store.upsert_bid(conn, item)
            found += 1
            new_n += int(is_new)

        # 2. Live multi-engine municipal/state/federal search
        seen_urls: set[str] = set()
        for q in queries:
            hits = acq_scanner._search_web_multi(cli, q, max_results=max_per_query)
            for h in hits:
                url = str(h.get("url") or "").strip()
                title = str(h.get("title") or "").strip()
                snippet = str(h.get("snippet") or "").strip()
                if not url or not title or url in seen_urls:
                    continue
                seen_urls.add(url)
                host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
                blob = f"{title} {snippet} {host}"
                fit, matched = score_bid_fit(blob, keywords, regions)
                if fit < 42:
                    continue
                jurisdiction = "Manistee / Local MI" if "manistee" in blob.lower() else (
                    "Federal (SAM.gov)" if "sam.gov" in host else ("State of Michigan" if "michigan.gov" in host else primary_region)
                )
                due = _extract_date(blob)
                val_num = _parse_money(blob)
                bid = {
                    "bid_key": _key("bid", url, title),
                    "title": title,
                    "agency": host,
                    "jurisdiction": jurisdiction,
                    "source": host,
                    "url": url,
                    "due_date": due,
                    "estimated_value": f"${val_num:,}" if val_num else "",
                    "fit_score": fit,
                    "matched_keywords": ", ".join(matched),
                    "summary": snippet[:450],
                }
                _, is_new = cmd_store.upsert_bid(conn, bid)
                found += 1
                new_n += int(is_new)
    finally:
        if owns:
            cli.close()

    cmd_store.record_run(
        conn, kind="bids", found_count=found, new_count=new_n,
        detail=f"Scanned {len(queries)} municipal/state/federal bid feeds for {', '.join(regions[:2])}",
        started_at=started,
    )
    return {"found": found, "new": new_n}


# =====================================================================
# 2. OFF-MARKET DISTRESSED PROPERTY RADAR
# =====================================================================

def _classify_distress(text: str) -> str:
    low = str(text or "").lower()
    if any(k in low for k in ("tax foreclosure", "tax-sale", "tax auction", "delinquent tax")):
        return "tax_foreclosure"
    if any(k in low for k in ("sheriff", "mortgage foreclosure", "foreclosure sale")):
        return "sheriff_sale"
    if any(k in low for k in ("probate", "estate sale", "personal representative", "heir")):
        return "probate"
    return "tax_delinquent"


def score_distressed_equity(text: str, assessed: int, min_bid: int, counties: list[str]) -> int:
    low = str(text or "").lower()
    score = 45
    if any(c.lower().replace(" county", "") in low for c in counties):
        score += 15
    if "manistee" in low:
        score += 10
    if any(k in low for k in ("duplex", "triplex", "fourplex", "multifamily", "rental", "house", "residential", "commercial")):
        score += 10
    if assessed > 0 and min_bid > 0 and min_bid < assessed:
        discount = (assessed - min_bid) / max(1, assessed)
        if discount >= 0.50:
            score += 20
        elif discount >= 0.25:
            score += 12
    return min(100, score)


def scan_distressed_properties(conn, *, max_queries: int = 5, max_per_query: int = 6, client: httpx.Client | None = None) -> dict[str, Any]:
    """Monitor county tax-foreclosure auctions, sheriff sales, and probate/estate real estate notices."""
    started = datetime.now().isoformat(timespec="seconds")
    counties = _split_csv(os.environ.get("CMD_DISTRESSED_COUNTIES", ""), DEFAULT_DISTRESSED_COUNTIES)
    primary = counties[0] if counties else "Manistee County"
    county_or = " OR ".join(f'"{c}"' for c in counties[:3])

    queries = [
        f'site:tax-sale.info ("Manistee" OR {county_or}) Michigan',
        f'("tax foreclosure" OR "foreclosed properties" OR "delinquent tax sale") ({county_or}) Michigan',
        f'("sheriff sale" OR "mortgage foreclosure notice" OR "foreclosure auction") ({county_or}) Michigan',
        f'("probate" OR "estate sale" OR "estate of") ("real estate" OR "house" OR "property" OR "duplex") ({county_or}) Michigan',
        f'("Manistee County Treasurer" OR "Manistee County") ("tax sale" OR "foreclosure" OR "land bank")',
    ][:max(1, int(max_queries))]

    owns = client is None
    cli = client or httpx.Client(timeout=14.0)
    found = 0
    new_n = 0
    try:
        seen_urls: set[str] = set()
        for q in queries:
            hits = acq_scanner._search_web_multi(cli, q, max_results=max_per_query)
            for h in hits:
                url = str(h.get("url") or "").strip()
                title = str(h.get("title") or "").strip()
                snippet = str(h.get("snippet") or "").strip()
                if not url or not title or url in seen_urls:
                    continue
                seen_urls.add(url)
                host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
                blob = f"{title} {snippet}"
                dtype = _classify_distress(blob)
                min_bid = _parse_money(blob)
                assessed = 0
                county_match = primary
                for c in counties:
                    if c.lower().replace(" county", "") in blob.lower():
                        county_match = c
                        break
                eq_score = score_distressed_equity(blob, assessed, min_bid, counties)
                prop = {
                    "prop_key": _key("dist", url, title),
                    "address": title[:220],
                    "county": county_match,
                    "state": "MI",
                    "distress_type": dtype,
                    "source": host,
                    "url": url,
                    "owner_name": "",
                    "owner_contact": "",
                    "assessed_value": assessed,
                    "minimum_bid": min_bid,
                    "sale_date": _extract_date(blob),
                    "equity_score": eq_score,
                    "summary": snippet[:450],
                }
                _, is_new = cmd_store.upsert_distressed(conn, prop)
                found += 1
                new_n += int(is_new)
    finally:
        if owns:
            cli.close()

    cmd_store.record_run(
        conn, kind="distressed", found_count=found, new_count=new_n,
        detail=f"Scanned tax-foreclosure, sheriff-sale & probate feeds across {', '.join(counties[:3])}",
        started_at=started,
    )
    return {"found": found, "new": new_n}


def push_distressed_to_acquisitions(conn, prop_id: int) -> tuple[bool, int, str]:
    """Push a distressed property directly into the Seller-Financing Acquisitions pipeline."""
    prop = cmd_store.get_distressed(conn, prop_id)
    if not prop:
        return False, 0, "Property not found."
    acq_conn = acq_store.connect()
    try:
        price_num = int(prop.get("minimum_bid") or prop.get("assessed_value") or 0) or None
        deal = {
            "deal_key": f"distressed:{prop['prop_key']}",
            "title": f"{prop['address']} ({prop['distress_type'].replace('_', ' ').title()})",
            "asset_type": "real_estate",
            "platform": prop.get("source") or "distressed-radar",
            "listing_url": prop.get("url") or "",
            "location": f"{prop.get('county') or 'Manistee County'}, {prop.get('state') or 'MI'}",
            "asking_price": f"${price_num:,}" if price_num else "",
            "asking_price_num": price_num,
            "cash_flow": "",
            "terms_note": f"Off-market {prop['distress_type'].replace('_', ' ')} lead — direct owner Michigan Land Contract / seller-financing outreach",
            "financing_score": max(75, int(prop.get("equity_score") or 75)),
            "financing_signals": "OFF-MARKET DISTRESSED, LAND CONTRACT TARGET",
            "zero_down": 1,
            "priority_tier": "zero_down",
            "broker_name": prop.get("owner_name") or "",
            "broker_email": prop.get("owner_contact") if "@" in str(prop.get("owner_contact") or "") else "",
            "broker_phone": prop.get("owner_contact") if "@" not in str(prop.get("owner_contact") or "") else "",
            "excerpt": prop.get("summary") or "",
        }
        deal_id, _ = acq_store.upsert_deal(acq_conn, deal)
    finally:
        acq_conn.close()
    cmd_store.mark_distressed_pushed(conn, prop_id, deal_id)
    return True, deal_id, f"Pushed to Acquisitions pipeline as Deal #{deal_id}."


# =====================================================================
# 3. RURAL & REHAB GRANT / CHEAP-CAPITAL HUNTER
# =====================================================================

_CORE_MICHIGAN_RURAL_PROGRAMS: tuple[dict[str, Any], ...] = (
    {
        "grant_key": "core:usda-reap-mi",
        "title": "USDA REAP — Rural Energy for America Program (Grants & Loan Guarantees)",
        "agency": "USDA Rural Development (Michigan)",
        "program_type": "grant_and_loan",
        "region": "Rural Michigan / Manistee County Eligible",
        "url": "https://www.rd.usda.gov/programs-services/energy-programs/rural-energy-america-program-renewable-energy-systems-energy-efficiency-improvement-guaranteed-loans",
        "amount_range": "Up to 50% Grant / 75% Loan Guarantee",
        "deadline": "Rolling Quarterly Cycles",
        "fit_score": 92,
        "eligibility": "Rural small businesses & agricultural producers in Manistee County / rural MI upgrading HVAC, insulation, lighting, or solar.",
        "summary": "Covers energy-efficiency upgrades and renewable energy systems for rural small businesses and commercial/rental properties.",
    },
    {
        "grant_key": "core:mshda-mi-neighborhood",
        "title": "MSHDA MI Neighborhood & Missing Middle Housing Rehab Capital",
        "agency": "Michigan State Housing Development Authority (MSHDA)",
        "program_type": "housing_rehab",
        "region": "Michigan / Northern Lower Peninsula",
        "url": "https://www.michigan.gov/mshda/neighborhoods/mi-neighborhood",
        "amount_range": "$15,000 – $500,000+ per project",
        "deadline": "Annual / Rolling Regional Allocations",
        "fit_score": 90,
        "eligibility": "Local housing developers, rental owners & municipal partners rehabilitating or adding workforce rental units in Michigan.",
        "summary": "Supports residential rehabilitation, duplex/multifamily upgrades, and workforce rental unit creation across rural Michigan counties.",
    },
    {
        "grant_key": "core:medc-match-main",
        "title": "MEDC Match on Main & Revitalization / Placemaking Grants",
        "agency": "Michigan Economic Development Corporation (MEDC)",
        "program_type": "grant",
        "region": "Michigan Downtowns (Manistee DDA Eligible)",
        "url": "https://www.miplace.org/programs/match-on-main/",
        "amount_range": "Up to $25,000 (Match on Main)",
        "deadline": "Spring & Fall Windows",
        "fit_score": 88,
        "eligibility": "New or expanding small businesses and mixed-use commercial/upper-story residential owners partnering through local DDA/Main Street.",
        "summary": "Reimbursement grants for interior renovations, equipment, fixtures, and facade/building revitalization in Manistee & Northern MI.",
    },
    {
        "grant_key": "core:usda-rbdg-mi",
        "title": "USDA Rural Business Development & B&I Guaranteed Loan Program",
        "agency": "USDA Rural Development (Michigan)",
        "program_type": "low_interest_loan",
        "region": "Manistee County & Rural Michigan",
        "url": "https://www.rd.usda.gov/programs-services/business-programs/business-industry-loan-guarantees",
        "amount_range": "Up to 80% Federal Loan Guarantee",
        "deadline": "Open Year-Round",
        "fit_score": 86,
        "eligibility": "Rural operating businesses & commercial real estate acquisitions in populations under 50,000 (all of Manistee County qualifies).",
        "summary": "Long-term low-rate acquisition, equipment, and real estate financing backed by USDA guarantee for rural Michigan companies.",
    },
)


def scan_grants(conn, *, client: httpx.Client | None = None) -> dict[str, Any]:
    """Scan official Grants.gov REST API + Michigan/Manistee rural & housing rehab programs."""
    started = datetime.now().isoformat(timespec="seconds")
    found = 0
    new_n = 0

    # 1. Seed / refresh verified core Michigan & Manistee County capital programs
    for prog in _CORE_MICHIGAN_RURAL_PROGRAMS:
        _, is_new = cmd_store.upsert_grant(conn, prog)
        found += 1
        new_n += int(is_new)

    # 2. Live Grants.gov public Search2 JSON API (no API key required)
    owns = client is None
    cli = client or httpx.Client(timeout=14.0)
    try:
        for kw in ("rural housing rehabilitation", "rural small business development"):
            try:
                r = cli.post(
                    "https://api.grants.gov/v1/api/search2",
                    json={"keyword": kw, "oppStatuses": "posted|forecasted", "rows": 8},
                    headers={"User-Agent": _UA, "Content-Type": "application/json"},
                    timeout=12.0,
                )
                if r.status_code != 200:
                    continue
                hits = ((r.json() or {}).get("data") or {}).get("oppHits") or []
                for h in hits:
                    opp_id = str(h.get("id") or "").strip()
                    title = str(h.get("title") or "").strip()
                    if not title:
                        continue
                    url = f"https://www.grants.gov/search-results-detail/{opp_id}" if opp_id else "https://www.grants.gov"
                    agency = str(h.get("agency") or h.get("agencyCode") or "Federal Agency")
                    close = str(h.get("closeDate") or "Open")
                    fit = 78 if any(w in title.lower() for w in ("rural", "housing", "business", "energy", "community")) else 62
                    g = {
                        "grant_key": _key("grantsgov", url, title),
                        "title": title,
                        "agency": agency,
                        "program_type": "federal_grant",
                        "region": "Nationwide / Rural MI Eligible",
                        "url": url,
                        "amount_range": str(h.get("awardCeiling") or "See Notice"),
                        "deadline": close,
                        "fit_score": fit,
                        "eligibility": f"Grants.gov #{h.get('number') or opp_id} · Status: {h.get('oppStatus') or 'posted'}",
                        "summary": f"Live federal opportunity matching '{kw}' via Grants.gov.",
                    }
                    _, is_new = cmd_store.upsert_grant(conn, g)
                    found += 1
                    new_n += int(is_new)
            except Exception as exc:
                log.debug("Grants.gov query %r skipped: %s", kw, exc)
    finally:
        if owns:
            cli.close()

    cmd_store.record_run(
        conn, kind="grants", found_count=found, new_count=new_n,
        detail="Refreshed Michigan/Manistee rural capital programs + live Grants.gov API",
        started_at=started,
    )
    return {"found": found, "new": new_n}


# =====================================================================
# 4. GOVERNMENT & MUNICIPAL SURPLUS AUCTION WATCHER
# =====================================================================

def scan_surplus_auctions(conn, *, max_queries: int = 4, max_per_query: int = 6, client: httpx.Client | None = None) -> dict[str, Any]:
    """Watch GovDeals, PublicSurplus, GSA Auctions & Michigan MiBid for undervalued local equipment/property."""
    started = datetime.now().isoformat(timespec="seconds")
    keywords = _split_csv(os.environ.get("CMD_SURPLUS_KEYWORDS", ""), DEFAULT_SURPLUS_KEYWORDS)
    try:
        max_cap = max(100.0, float(os.environ.get("CMD_SURPLUS_MAX_BID", "5000") or "5000"))
    except ValueError:
        max_cap = 5000.0

    kw_expr = " OR ".join(f'"{k}"' for k in keywords[:5])
    queries = [
        f'site:govdeals.com Michigan ({kw_expr})',
        f'site:publicsurplus.com Michigan ({kw_expr})',
        f'site:gsaauctions.gov Michigan ({kw_expr})',
        f'("Michigan surplus" OR "MiBid" OR "Manistee" OR "municipal auction") ({kw_expr})',
    ][:max(1, int(max_queries))]

    owns = client is None
    cli = client or httpx.Client(timeout=14.0)
    found = 0
    new_n = 0
    try:
        seen_urls: set[str] = set()
        for q in queries:
            hits = acq_scanner._search_web_multi(cli, q, max_results=max_per_query)
            for h in hits:
                url = str(h.get("url") or "").strip()
                title = str(h.get("title") or "").strip()
                snippet = str(h.get("snippet") or "").strip()
                if not url or not title or url in seen_urls:
                    continue
                seen_urls.add(url)
                host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
                blob = f"{title} {snippet}"
                cur_bid = float(_parse_money(blob))
                if cur_bid > max_cap * 1.5:
                    continue
                matched_kw = ""
                for kw in keywords:
                    if kw.lower() in blob.lower():
                        matched_kw = kw
                        break
                score = 55
                if matched_kw:
                    score += 18
                if any(m in blob.lower() for m in ("manistee", "ludington", "cadillac", "traverse", "muskegon", "michigan")):
                    score += 15
                if 0 < cur_bid <= max_cap * 0.6:
                    score += 12
                lot = {
                    "lot_key": _key("surplus", url, title),
                    "title": title,
                    "platform": host,
                    "location": "Northern MI / Michigan" if any(m in blob.lower() for m in ("manistee", "traverse", "cadillac", "ludington")) else "Michigan",
                    "url": url,
                    "current_bid": cur_bid,
                    "max_bid_cap": round(max_cap, 2),
                    "closes_at": _extract_date(blob),
                    "category": matched_kw or "Municipal Surplus",
                    "matched_keyword": matched_kw,
                    "deal_score": min(100, score),
                    "summary": snippet[:450],
                }
                _, is_new = cmd_store.upsert_surplus(conn, lot)
                found += 1
                new_n += int(is_new)
    finally:
        if owns:
            cli.close()

    cmd_store.record_run(
        conn, kind="surplus", found_count=found, new_count=new_n,
        detail=f"Watched GovDeals/PublicSurplus/GSA/MiBid (max cap ${max_cap:,.0f})",
        started_at=started,
    )
    return {"found": found, "new": new_n}
