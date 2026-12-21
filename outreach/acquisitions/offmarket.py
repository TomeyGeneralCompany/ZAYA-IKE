"""Off-Market 'Retiring Owner' direct-to-owner acquisition discovery (zero broker commissions)."""

from __future__ import annotations

from datetime import datetime
import os
import re
from typing import Any

import httpx

from acquisitions import chambers, scanner, store as acq_store
from core.logbook import get_logger

log = get_logger(__name__)

DEFAULT_OFFMARKET_NICHES = (
    "laundromat",
    "self storage",
    "car wash",
    "auto repair",
    "HVAC",
    "plumbing",
    "small manufacturing",
    "machine shop",
)


def _niches() -> list[str]:
    raw = os.environ.get("ACQ_OFFMARKET_NICHES", "").strip()
    if raw:
        items = [x.strip() for x in re.split(r"[,;\n]+", raw) if x.strip()]
        if items:
            return items
    return list(DEFAULT_OFFMARKET_NICHES)


def import_from_local_leads_db(conn, *, limit: int = 20) -> dict[str, int]:
    """Mine El Grande's own local leads table for established niche businesses as off-market targets."""
    niches = [n.lower() for n in _niches()]
    try:
        rows = conn.execute(
            """SELECT name, category, website, email, email_status, phone, address
               FROM leads
               WHERE email IS NOT NULL AND email != ''
                 AND COALESCE(email_status, 'unknown') IN ('valid', 'manual', 'unknown', 'verified', 'deliverable')
               ORDER BY rowid DESC
               LIMIT 300"""
        ).fetchall()
    except Exception as exc:
        log.warning("Off-market local leads query skipped: %s", exc)
        return {"checked": 0, "new": 0}

    checked = 0
    inserted = 0
    for r in rows:
        if inserted >= limit:
            break
        name = str(r["name"] or "").strip()
        cat = str(r["category"] or "").strip()
        blob = f"{name} {cat}".lower()
        if not any(n in blob for n in niches):
            continue
        checked += 1
        website = str(r["website"] or "").strip()
        loc = str(r["address"] or "").strip()
        deal = {
            "deal_key": f"offmarket:{scanner._canonical_key(website, name)}",
            "title": f"{name} (Off-Market Direct Owner)",
            "asset_type": "real_estate" if any(k in blob for k in ("storage", "apartments", "properties", "realty")) else "business",
            "platform": "off-market-direct",
            "listing_url": website,
            "location": loc or os.environ.get("ACQ_REGIONS", "Michigan"),
            "asking_price": "",
            "asking_price_num": None,
            "cash_flow": "",
            "terms_note": "Off-market direct-to-owner zero-down / seller-financed retirement buyout target",
            "financing_score": 82,
            "financing_signals": "OFF-MARKET DIRECT, ZERO DOWN PRIORITY",
            "zero_down": 1,
            "priority_tier": "zero_down",
            "broker_name": "",
            "broker_email": str(r["email"] or "").strip().lower(),
            "email_status": str(r["email_status"] or "valid").strip(),
            "broker_phone": str(r["phone"] or "").strip(),
            "excerpt": f"Established local {cat or 'business'} discovered in El Grande local directory — no broker commission.",
        }
        _, is_new = acq_store.upsert_deal(conn, deal)
        inserted += int(is_new)
    return {"checked": checked, "new": inserted}


def run_offmarket_scan(conn, *, max_queries: int = 3, max_per_query: int = 6) -> dict[str, Any]:
    """Find unlisted, established local businesses directly (El Grande local DB + live web discovery)."""
    started = datetime.now().isoformat(timespec="seconds")
    local_res = import_from_local_leads_db(conn, limit=15)

    regions_raw = os.environ.get("ACQ_REGIONS", "Michigan, Midwest").strip() or "Michigan"
    region = re.split(r"[,;\n]+", regions_raw)[0].strip() or "Michigan"
    niches = _niches()[:max(1, int(max_queries))]
    queries = [f'"{niche}" {region} "family owned" OR "established" contact email' for niche in niches]

    web_found = 0
    web_new = 0
    seen: set[str] = set()
    try:
        with httpx.Client(timeout=14.0) as client:
            for q in queries:
                hits = scanner._search_web_multi(client, q, max_results=max_per_query)
                for hit in hits:
                    u = hit["url"]
                    if u in seen or any(b in u.lower() for b in ("bizbuysell", "bizquest", "loopnet", "crexi", "yelp", "facebook")):
                        continue
                    seen.add(u)
                    deal = scanner.inspect_listing_url(
                        client,
                        u,
                        hint_title=hit.get("title", ""),
                        hint_snippet=hit.get("snippet", ""),
                        default_region=region,
                    )
                    if not deal or not (deal.get("broker_email") or deal.get("broker_phone")):
                        continue
                    deal["deal_key"] = f"offmarket:{deal['deal_key']}"
                    deal["platform"] = "off-market-direct"
                    deal["zero_down"] = 1
                    deal["priority_tier"] = "zero_down"
                    deal["financing_score"] = max(int(deal.get("financing_score") or 0), 80)
                    deal["financing_signals"] = "OFF-MARKET DIRECT, ZERO DOWN PRIORITY"
                    deal["terms_note"] = "Off-market direct owner outreach — zero-down seller-financed retirement exit"
                    _, is_new = acq_store.upsert_deal(conn, deal)
                    web_found += 1
                    web_new += int(is_new)
    except Exception as exc:
        log.warning("Off-market web scan partial error: %s", exc)

    chamber_res = {"members_found": 0, "new": 0, "aging_owners": 0}
    if os.environ.get("ACQ_CHAMBER_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off"):
        try:
            chamber_res = chambers.scan_chambers(conn, max_per_chamber=8)
        except Exception as exc:
            log.warning("Chamber directory harvest skipped: %s", exc)

    total_new = local_res["new"] + web_new + int(chamber_res.get("new") or 0)
    total_found = local_res["checked"] + web_found + int(chamber_res.get("members_found") or 0)
    acq_store.record_run(
        conn,
        kind="offmarket",
        query="; ".join(queries),
        found_count=total_found,
        new_count=total_new,
        outcome="ok",
        detail=(
            f"Local DB: {local_res['new']} new | Web: {web_new} new | "
            f"Chambers: {int(chamber_res.get('new') or 0)} new ({int(chamber_res.get('aging_owners') or 0)} aging-owner)"
        ),
        started_at=started,
        ended_at=datetime.now().isoformat(timespec="seconds"),
    )
    return {
        "found": total_found,
        "new": total_new,
        "local_new": local_res["new"],
        "web_new": web_new,
        "chamber_new": int(chamber_res.get("new") or 0),
        "aging_owners": int(chamber_res.get("aging_owners") or 0),
    }
