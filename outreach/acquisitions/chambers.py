"""Direct Local Chamber of Commerce & Aging-Owner Off-Market Business Harvester.

Scrapes Northern Michigan Chamber of Commerce member directories (plus any
user-configured ACQ_CHAMBER_URLS), extracts member websites & direct owner
contact details, detects aging / retiring-owner signals (established 20+ years,
family-owned, multi-generation, retirement keywords), and inserts high-priority
zero-broker-commission targets into acquisition_deals.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import html as html_lib
import os
import re
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from acquisitions import scanner, store as acq_store
from core.logbook import get_logger

log = get_logger(__name__)

# Default Northern Michigan Chambers around Manistee / Traverse City / Ludington / Cadillac / Benzie
DEFAULT_CHAMBERS: tuple[tuple[str, str, str], ...] = (
    ("Manistee Area Chamber", "Manistee, MI", "https://www.manisteechamber.com/list/"),
    ("Ludington & Scottville Chamber", "Ludington, MI", "https://www.ludington.org/list/"),
    ("Cadillac Area Chamber", "Cadillac, MI", "https://www.cadillac.org/list/"),
    ("Benzie County Chamber", "Benzonia, MI", "https://www.benzie.org/list/"),
    ("Traverse Connect", "Traverse City, MI", "https://business.traverseconnect.com/list/"),
)

_SKIP_DOMAINS = (
    "facebook.com", "instagram.com", "twitter.com", "x.com", "linkedin.com",
    "youtube.com", "tiktok.com", "yelp.com", "google.com", "maps.google.com",
    "chambermaster.com", "growthzoneapp.com", "growthzone.com", "apple.com",
    "bizbuysell.com", "bizquest.com", "loopnet.com", "crexi.com", "w3.org",
    "wordpress.org", "cloudflare.com", "adobe.com", "mailto:", "tel:", "javascript:",
)

_SKIP_TITLE_WORDS = (
    "chamber of commerce", "login", "member login", "join now", "join the chamber",
    "events", "calendar", "contact us", "privacy policy", "terms of use",
    "home", "about us", "directory", "search", "hot deals", "job postings",
    "news", "sponsor", "advertise", "donate", "register", "click here", "learn more",
    "visit website", "website", "facebook", "instagram", "linkedin", "twitter",
)

_SINCE_RE = re.compile(
    r"(?:since|est\.?|established|founded(?:\s+in)?|serving[^.\n]{0,35}since|in\s+business\s+since|operating\s+since)\s*(19[2-9]\d|200[0-6])\b",
    re.IGNORECASE,
)
_YEARS_RE = re.compile(
    r"\b(?:over\s+|more\s+than\s+)?([2-8]\d)\+?\s+years?\s+(?:of\s+(?:experience|service|excellence|quality)|in\s+business|serving)\b",
    re.IGNORECASE,
)
_CARD_RE = re.compile(
    r"""<(?:div|li|article)[^>]+class=["'][^"']*(?:gz-list-card|gz-results-card|mn-list-item|member-item|chamber-member|listing-item|directory-item)[^"']*["'][^>]*>(.*?)</(?:div|li|article)>""",
    re.IGNORECASE | re.DOTALL,
)
_HEADING_RE = re.compile(
    r"""<(?:h[2-5]|a[^>]+class=["'][^"']*(?:title|name|gz-card-title)[^"']*["'])[^>]*>(.*?)</(?:h[2-5]|a)>""",
    re.IGNORECASE | re.DOTALL,
)
_HREF_RE = re.compile(r"""href=["']([^"']+)["']""", re.IGNORECASE)
_ANCHOR_RE = re.compile(r"""<a[^>]+href=["']([^"']+)["'][^>]*>(.*?)</a>""", re.IGNORECASE | re.DOTALL)


def detect_aging_owner_signals(text: str, *, current_year: int | None = None) -> dict[str, Any]:
    """Detect established 20+ year / family-owned / retiring-owner buyout signals in page text."""
    yr_now = current_year or datetime.now().year
    blob = str(text or "")
    low = blob.lower()
    signals: list[str] = []
    years_in_business = 0
    founded_year = 0
    boost = 0

    m_since = _SINCE_RE.search(blob)
    if m_since:
        founded_year = int(m_since.group(1))
        years_in_business = max(0, yr_now - founded_year)
        if years_in_business >= 20:
            signals.append(f"EST. {founded_year} ({years_in_business} YRS)")
            boost += 10
        elif years_in_business >= 12:
            signals.append(f"EST. {founded_year} ({years_in_business} YRS)")
            boost += 5

    m_yrs = _YEARS_RE.search(blob)
    if m_yrs:
        yrs = int(m_yrs.group(1))
        if yrs > years_in_business:
            years_in_business = yrs
        if yrs >= 20 and not any("YRS" in s for s in signals):
            signals.append(f"{yrs}+ YRS IN BUSINESS")
            boost += 8

    if any(k in low for k in ("family owned", "family-owned", "family run", "family-run", "locally owned")):
        signals.append("FAMILY-OWNED")
        boost += 4

    if any(k in low for k in ("second generation", "2nd generation", "third generation", "3rd generation", "multi-generation")):
        signals.append("MULTI-GENERATION")
        boost += 4

    if any(k in low for k in ("retiring", "retirement", "stepping back", "succession", "new ownership", "passing the torch")):
        signals.append("RETIRING OWNER SIGNAL")
        boost += 8

    is_aging = years_in_business >= 20 or "RETIRING OWNER SIGNAL" in signals or "MULTI-GENERATION" in signals
    return {
        "is_aging_owner": is_aging,
        "founded_year": founded_year,
        "years_in_business": years_in_business,
        "score_boost": min(16, boost),
        "signals": signals,
    }


def _clean_text(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", str(raw or ""))
    txt = html_lib.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def _is_external_member_url(url: str, chamber_host: str) -> bool:
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.netloc or "").lower().lstrip("www.")
    if not host or host == chamber_host:
        return False
    if any(skip in host for skip in _SKIP_DOMAINS):
        return False
    return True


def extract_chamber_members(
    html_text: str,
    base_url: str,
    *,
    default_region: str = "Michigan",
    max_members: int = 25,
) -> list[dict[str, str]]:
    """Parse ChamberMaster / GrowthZone / WordPress member directory HTML into business records."""
    chamber_host = (urlparse(base_url).netloc or "").lower().lstrip("www.")
    out: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    seen_names: set[str] = set()

    # Pattern 1: Structured member cards
    for block in _CARD_RE.findall(html_text):
        if len(out) >= max_members:
            break
        heading = _HEADING_RE.search(block)
        name = _clean_text(heading.group(1)) if heading else ""
        links = _HREF_RE.findall(block)
        ext_url = ""
        email = ""
        phone = ""
        for href in links:
            h_low = href.strip().lower()
            if h_low.startswith("mailto:") and not email:
                email = href.split(":", 1)[1].split("?")[0].strip().lower()
            elif h_low.startswith("tel:") and not phone:
                phone = href.split(":", 1)[1].strip()
            else:
                abs_u = urljoin(base_url, href.strip())
                if not ext_url and _is_external_member_url(abs_u, chamber_host):
                    ext_url = abs_u
        if not name and ext_url:
            name = (urlparse(ext_url).netloc or "").lstrip("www.").split(".")[0].replace("-", " ").title()
        if not name or name.lower() in _SKIP_TITLE_WORDS or len(name) < 3:
            continue
        key = ext_url.lower() if ext_url else name.lower()
        if key in seen_urls or name.lower() in seen_names:
            continue
        if not (ext_url or email or phone):
            continue
        seen_urls.add(key)
        seen_names.add(name.lower())
        out.append({
            "name": name[:110],
            "website": ext_url,
            "email": email,
            "phone": phone,
            "location": default_region,
            "snippet": _clean_text(block)[:240],
        })

    # Pattern 2: Generic directory anchor extraction for simpler WordPress/HTML Chamber lists
    if len(out) < max_members:
        for m in _ANCHOR_RE.finditer(html_text):
            if len(out) >= max_members:
                break
            href = m.group(1).strip()
            label = _clean_text(m.group(2))
            abs_u = urljoin(base_url, href)
            if not _is_external_member_url(abs_u, chamber_host):
                continue
            if not label or len(label) < 3 or len(label) > 95:
                continue
            low_lbl = label.lower()
            if any(w == low_lbl or low_lbl.startswith(w + " ") for w in _SKIP_TITLE_WORDS):
                continue
            norm_u = abs_u.rstrip("/").lower()
            if norm_u in seen_urls or low_lbl in seen_names:
                continue
            seen_urls.add(norm_u)
            seen_names.add(low_lbl)
            out.append({
                "name": label[:110],
                "website": abs_u,
                "email": "",
                "phone": "",
                "location": default_region,
                "snippet": "",
            })

    return out


def configured_chambers(custom_urls: list[str] | None = None) -> list[tuple[str, str, str]]:
    """Return list of (chamber_name, region, directory_url) combining defaults + ACQ_CHAMBER_URLS."""
    chambers = list(DEFAULT_CHAMBERS)
    extra_raw = os.environ.get("ACQ_CHAMBER_URLS", "").strip()
    extra_list = list(custom_urls or [])
    if extra_raw:
        extra_list.extend(re.split(r"[\n,;]+", extra_raw))
    seen = {u.rstrip("/").lower() for _, _, u in chambers}
    default_region = re.split(r"[,;\n]+", os.environ.get("ACQ_REGIONS", "Michigan"))[0].strip() or "Michigan"
    for raw_u in extra_list:
        u = str(raw_u or "").strip()
        if not u.startswith(("http://", "https://")):
            continue
        if u.rstrip("/").lower() in seen:
            continue
        seen.add(u.rstrip("/").lower())
        host = (urlparse(u).netloc or "Custom Chamber").lstrip("www.")
        chambers.append((f"Chamber ({host})", default_region, u))
    return chambers


def scan_chambers(
    conn,
    *,
    max_per_chamber: int = 12,
    custom_urls: list[str] | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Harvest local Chamber directories, inspect member sites for contact + aging-owner signals, and insert deals."""
    started = datetime.now().isoformat(timespec="seconds")
    chambers = configured_chambers(custom_urls=custom_urls)
    chambers_scanned = 0
    members_found = 0
    new_count = 0
    aging_count = 0
    errors: list[str] = []

    owns = client is None
    if owns:
        client = httpx.Client(
            timeout=12.0,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) ElGrandeAcquisitions/0.26"},
        )
    try:
        for ch_name, ch_region, ch_url in chambers:
            try:
                r = client.get(ch_url, timeout=12.0)
                if r.status_code != 200 or not r.text:
                    errors.append(f"{ch_name}: HTTP {r.status_code}")
                    continue
                chambers_scanned += 1
                members = extract_chamber_members(
                    r.text, ch_url, default_region=ch_region, max_members=max(1, int(max_per_chamber))
                )
            except Exception as exc:
                errors.append(f"{ch_name}: {str(exc)[:80]}")
                continue

            for m in members:
                members_found += 1
                website = m.get("website", "")
                email = m.get("email", "")
                phone = m.get("phone", "")
                site_text = m.get("snippet", "")
                inspected: dict[str, Any] | None = None

                if website:
                    try:
                        inspected = scanner.inspect_listing_url(
                            client,
                            website,
                            hint_title=m["name"],
                            hint_snippet=m.get("snippet", ""),
                            default_region=ch_region,
                        )
                        if inspected:
                            email = email or str(inspected.get("broker_email") or "")
                            phone = phone or str(inspected.get("broker_phone") or "")
                            site_text = " ".join(filter(None, [
                                site_text,
                                str(inspected.get("title") or ""),
                                str(inspected.get("excerpt") or ""),
                                str(inspected.get("terms_note") or ""),
                            ]))
                    except Exception as exc:
                        log.debug("Chamber member inspect skipped for %s: %s", website, exc)
                    if not detect_aging_owner_signals(site_text)["signals"]:
                        try:
                            rs = client.get(website, timeout=8.0)
                            if rs.status_code == 200 and rs.text:
                                site_text = site_text + " " + _clean_text(rs.text[:16000])
                        except Exception:
                            pass

                if not (email or phone):
                    continue

                aging = detect_aging_owner_signals(site_text)
                if aging["is_aging_owner"]:
                    aging_count += 1

                base_score = max(int((inspected or {}).get("financing_score") or 0), 82)
                final_score = min(98, base_score + int(aging["score_boost"]))
                sig_parts = ["CHAMBER DIRECTORY", "OFF-MARKET DIRECT"]
                sig_parts.extend(aging["signals"])
                sig_parts.append("ZERO DOWN PRIORITY")

                key_src = (website or f"{ch_name}:{m['name']}").lower().strip()
                deal_key = f"chamber:{hashlib.sha1(key_src.encode('utf-8')).hexdigest()[:16]}"
                title_suffix = f" ({aging['signals'][0]})" if aging["signals"] else " (Chamber Direct)"
                deal: dict[str, Any] = {
                    "deal_key": deal_key,
                    "title": f"{m['name']}{title_suffix}"[:140],
                    "asset_type": (inspected or {}).get("asset_type") or "business",
                    "platform": "off-market-direct",
                    "listing_url": website or ch_url,
                    "location": (inspected or {}).get("location") or ch_region,
                    "asking_price": "",
                    "asking_price_num": None,
                    "cash_flow": "",
                    "terms_note": (
                        f"Harvested from {ch_name} — direct owner retirement/seller-finance buyout target"
                        + (f" ({', '.join(aging['signals'])})" if aging["signals"] else "")
                    ),
                    "financing_score": final_score,
                    "financing_signals": ", ".join(sig_parts),
                    "zero_down": 1,
                    "priority_tier": "zero_down",
                    "broker_name": (inspected or {}).get("broker_name") or "",
                    "broker_email": email.strip().lower(),
                    "email_status": (inspected or {}).get("email_status") or ("valid" if email else "unknown"),
                    "broker_phone": phone.strip(),
                    "excerpt": (
                        f"Direct local business from {ch_name}"
                        + (f" — {', '.join(aging['signals'])}" if aging["signals"] else "")
                        + ". Zero broker commission."
                    )[:300],
                }
                _, is_new = acq_store.upsert_deal(conn, deal)
                new_count += int(is_new)
    finally:
        if owns and client is not None:
            client.close()

    acq_store.record_run(
        conn,
        kind="chambers",
        query=", ".join(name for name, _, _ in chambers)[:250],
        found_count=members_found,
        new_count=new_count,
        outcome="ok" if chambers_scanned > 0 else "partial",
        detail=(
            f"Chambers: {chambers_scanned}/{len(chambers)} | Members: {members_found} | "
            f"New: {new_count} | Aging-Owner Signals: {aging_count}"
            + (f" | Notes: {'; '.join(errors[:2])}" if errors else "")
        )[:350],
        started_at=started,
        ended_at=datetime.now().isoformat(timespec="seconds"),
    )
    return {
        "ok": True,
        "chambers_scanned": chambers_scanned,
        "chambers_total": len(chambers),
        "members_found": members_found,
        "new": new_count,
        "aging_owners": aging_count,
        "errors": errors,
    }
