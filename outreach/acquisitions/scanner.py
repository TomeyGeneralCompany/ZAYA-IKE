"""Live business brokerage & real estate seller-financing opportunity scanner.

Discovers listings from business brokerages and real estate platforms via:
  1. Direct live brokerage/platform search queries (DuckDuckGo HTML search targeting
     BizBuySell, BizQuest, BusinessesForSale, LoopNet, Crexi, Craigslist, FSBO, and
     regional business brokerages for seller-financing / owner-carry / land-contract deals).
  2. Direct monitoring of any user-configured brokerage or listing URLs.
  3. Direct paste/CSV import of brokerage listings or broker contacts.
"""

from __future__ import annotations

import csv
from datetime import datetime
import base64
import hashlib
import html
import io
import os
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import httpx

from acquisitions import browser_scraper, store as acq_store
from core.logbook import get_logger
from enrichment import verify

log = get_logger(__name__)

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_FINANCING_WEIGHTS: tuple[tuple[str, int, str], ...] = (
    (r"\bseller\s+financ(?:ing|ed)\b", 40, "seller financing"),
    (r"\bowner\s+financ(?:ing|ed)\b", 40, "owner financing"),
    (r"\bowner\s+will\s+carry\b|\bseller\s+will\s+carry\b|\bseller\s+carry(?:back)?\b", 40, "seller carryback"),
    (r"\bland\s+contract\b", 38, "land contract"),
    (r"\bcreative\s+financ(?:ing|ed)\b|\bterms\s+available\b|\bflexible\s+terms\b", 25, "flexible terms"),
    (r"\brent[\s-]+to[\s-]+own\b|\blease[\s-]+option\b|\bmaster\s+lease\b", 25, "lease option"),
    (r"\bassumable\b|\bsubject[\s-]+to\b", 22, "assumable financing"),
    (r"\bretir(?:ing|ement)\b|\bmotivated\s+seller\b|\bmust\s+sell\b", 15, "motivated/retiring seller"),
    (r"\bdown\s+payment\b|\bnegotiable\s+terms\b", 12, "negotiable terms"),
)

_REAL_ESTATE_HINTS = re.compile(
    r"\b(real\s+estate|commercial\s+property|multifamily|multi-family|apartment|duplex|triplex|fourplex|"
    r"mobile\s+home\s+park|self[\s-]+storage|warehouse|industrial\s+building|strip\s+mall|retail\s+building|"
    r"rental\s+propert|single[\s-]+family|sfh|townhome|condo|residential\s+rental|investment\s+propert|acres|cap\s+rate|noi|land\s+contract|loopnet|crexi|zillow|realtor|fsbo|manistee\s+(?:home|house|rental|duplex|property))\b",
    re.I,
)

_LABELED_PRICE_RE = re.compile(
    r"(?:asking\s*price|list\s*price|offering\s*price|purchase\s*price|sale\s*price)\s*[:\-]?\s*\$\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+(?:\.[0-9]+)?\s*[mk]\b)",
    re.I,
)
_PRICE_RE = re.compile(
    r"(?:asking\s*price|price|list\s*price|for\s+sale\s+at)?\s*[:\-]?\s*\$\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+(?:\.[0-9]+)?\s*[mk]\b)",
    re.I,
)
_CASHFLOW_RE = re.compile(
    r"(?:cash\s*flow|sde|ebitda|noi|net\s+income)\s*[:\-]?\s*\$\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+(?:\.[0-9]+)?\s*[mk]\b)",
    re.I,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24}")
_PHONE_RE = re.compile(r"(?:\+?1[\s.\-]?)?\(?([2-9][0-9]{2})\)?[\s.\-]?([0-9]{3})[\s.\-]?([0-9]{4})")
_SKIP_EMAIL_DOMAINS = frozenset({
    "example.com", "example.org", "sentry.io", "wixpress.com", "cloudflare.com",
    "w3.org", "schema.org", "googleapis.com", "gstatic.com", "facebook.com",
    "twitter.com", "instagram.com", "youtube.com", "duckduckgo.com",
})

_ZERO_DOWN_RE = re.compile(
    r"\b(zero[\s-]+down|0\s*%?\s*down|\$0\s*down|no\s+money\s+down|no\s+cash\s+down|"
    r"nothing\s+down|no\s+down\s+payment|without\s+a\s+down\s+payment|"
    r"100\s*%\s*(?:seller|owner)\s+financ(?:ing|ed)|100\s*%\s*(?:seller|owner)\s+carry|"
    r"100\s*%\s*financing|full\s+(?:seller|owner)\s+financ(?:ing|ed)|"
    r"seller\s+will\s+carry\s+100|owner\s+will\s+carry\s+100|"
    r"zero\s+cash\s+out\s+of\s+pocket|take\s+over\s+payments|"
    r"subject[\s-]+to\s+(?:existing|mortgage|financing)|lease[\s-]+option|master\s+lease)\b",
    re.I,
)

DEFAULT_BROKERAGE_QUERIES = (
    'site:bizbuysell.com ("zero down" OR "no money down" OR "100% seller financing" OR "seller financing") {region}',
    'site:bizquest.com ("zero down" OR "no money down" OR "100% seller financing" OR "seller financing") {region}',
    'site:loopnet.com ("zero down" OR "no money down" OR "100% owner financing" OR "owner financing" OR "seller financing") {region}',
    'site:crexi.com ("zero down" OR "100% seller financing" OR "owner financing" OR "seller financing") {region}',
    '"business for sale" ("zero down" OR "no money down" OR "100% seller financing") {region}',
    '"owner financing" OR "land contract" OR "subject to" ("zero down" OR "no money down" OR "seller financing") real estate {region}',
    '("land contract" OR "owner financing" OR "seller financing") (duplex OR triplex OR fourplex OR multifamily OR "rental property" OR "investment property") {region}',
    '(site:zillow.com OR site:realtor.com OR site:forsalebyowner.com OR site:craigslist.org) ("land contract" OR "owner financing" OR "seller financing") {region}',
    'site:businessesforsale.com "seller financing" {region}',
    '"business broker" "seller financing" OR "owner carry" {region}',
)

MANISTEE_REAL_ESTATE_QUERIES = (
    '("land contract" OR "owner financing" OR "seller financing") ("Manistee" OR "Manistee County" OR "Onekama" OR "Bear Lake" OR "Filer City" OR "Kaleva") Michigan real estate',
    '("land contract" OR "owner financing" OR "seller financing") (duplex OR multifamily OR apartment OR rental OR house) ("Manistee" OR "Ludington" OR "Benzie" OR "Mason County") Michigan',
    'site:nmi.craigslist.org ("land contract" OR "owner financing" OR "seller financing") ("Manistee" OR "Ludington" OR "Onekama" OR "Bear Lake" OR "duplex")',
    '(site:zillow.com OR site:realtor.com OR site:loopnet.com OR site:crexi.com) ("land contract" OR "owner financing" OR "seller financing") "Manistee" Michigan',
)


def parse_price_number(raw: str) -> int | None:
    s = str(raw or "").strip().lower().replace("$", "").replace(",", "").strip()
    if not s:
        return None
    mult = 1
    if s.endswith("m"):
        mult = 1_000_000
        s = s[:-1].strip()
    elif s.endswith("k"):
        mult = 1_000
        s = s[:-1].strip()
    try:
        val = int(float(s) * mult)
        return val if val >= 1000 else None
    except ValueError:
        return None


_NEGATIVE_FINANCING_RE = re.compile(
    r"\b(no\s+seller\s+financ|no\s+owner\s+financ|cash\s+only|all[\s-]+cash\s+only|"
    r"no\s+terms\s+considered|will\s+not\s+carry|not\s+open\s+to\s+seller\s+financ)\b",
    re.I,
)


def is_zero_down(text: str) -> bool:
    """Return True when listing/terms indicate zero-down, 100% seller carry, or creative zero-cash structure."""
    blob = str(text or "")
    if _NEGATIVE_FINANCING_RE.search(blob):
        return False
    return bool(_ZERO_DOWN_RE.search(blob))


def score_seller_financing(text: str) -> tuple[int, list[str]]:
    """Deterministically score seller-financing & zero-down priority (0-100)."""
    blob = str(text or "")
    if _NEGATIVE_FINANCING_RE.search(blob):
        return 0, []
    score = 0
    matched: list[str] = []
    if _ZERO_DOWN_RE.search(blob):
        score += 45
        matched.append("ZERO DOWN PRIORITY")
    for pattern, weight, label in _FINANCING_WEIGHTS:
        if re.search(pattern, blob, re.I):
            score += weight
            if label not in matched:
                matched.append(label)
    return min(100, score), matched


def _strip_html(raw_html: str) -> tuple[str, str, list[str]]:
    title_m = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.I | re.S)
    title = html.unescape(re.sub(r"\s+", " ", title_m.group(1))).strip() if title_m else ""
    links = re.findall(r'href=["\']([^"\']+)["\']', raw_html, re.I)
    cleaned = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
    text = html.unescape(re.sub(r"<[^>]+>", " ", cleaned))
    text = re.sub(r"\s+", " ", text).strip()
    return title, text, links


def _extract_emails(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for m in _EMAIL_RE.findall(text):
        addr = m.strip().lower().rstrip(".,;:)")
        domain = addr.rsplit("@", 1)[-1]
        if domain in _SKIP_EMAIL_DOMAINS or addr.endswith((".png", ".jpg", ".svg", ".css", ".js")):
            continue
        if addr not in seen:
            seen.add(addr)
            found.append(addr)
    return found


def _extract_phone(text: str) -> str:
    m = _PHONE_RE.search(text)
    if not m:
        return ""
    return f"({m.group(1)}) {m.group(2)}-{m.group(3)}"


def _extract_html_contacts(raw_html: str, links: list[str], plain_text: str) -> tuple[list[str], str]:
    """Extract emails & phone from visible text, mailto:/tel: hrefs, and JSON-LD structured data."""
    chunks: list[str] = [plain_text]
    for href in links:
        low = href.lower().strip()
        if low.startswith("mailto:"):
            addr = unquote(href[7:].split("?", 1)[0]).strip()
            if addr:
                chunks.append(addr)
        elif low.startswith("tel:"):
            chunks.append(unquote(href[4:]).strip())
    for ld in re.findall(r"""<script[^>]+type=["']application/ld\+json["'][^>]*>(.*?)</script>""", raw_html or "", re.I | re.S):
        chunks.append(ld[:8000])
    joined = " ".join(chunks)
    return _extract_emails(joined), _extract_phone(joined)


def _extract_terms_snippet(text: str) -> str:
    m = re.search(
        r"([^.!?]{0,90}(?:seller\s+financ|owner\s+financ|owner\s+will\s+carry|land\s+contract|carryback|terms\s+available|down\s+payment)[^.!?]{0,120})",
        text,
        re.I,
    )
    return m.group(1).strip()[:220] if m else ""


def _canonical_key(url: str, title: str) -> str:
    base = (url or "").strip().lower().split("#", 1)[0].rstrip("/")
    raw = base or title.strip().lower()
    return "acq-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _detect_asset_type(url: str, title: str, text: str) -> str:
    low = f"{url} {title} {text[:800]}".lower()
    if any(k in low for k in ("bizbuysell", "bizquest", "businessesforsale", "business for sale", "sde", "ebitda", "cash flow")):
        if not any(k in low for k in ("loopnet", "crexi", "multifamily", "apartment", "duplex", "land contract")):
            return "business"
    if _REAL_ESTATE_HINTS.search(low):
        return "real_estate"
    return "business"


def _search_duckduckgo_html(client: httpx.Client, query: str, max_results: int = 12) -> list[dict[str, str]]:
    """Query DuckDuckGo HTML search endpoint for live seller-financing brokerage/RE listings."""
    results: list[dict[str, str]] = []
    try:
        resp = client.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query, "kl": "us-en"},
            headers={"User-Agent": _UA, "Referer": "https://html.duckduckgo.com/"},
            timeout=15.0,
        )
        if resp.status_code >= 400:
            return results
        body = resp.text
        # Match result anchors and snippets
        blocks = re.findall(
            r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>(?:.*?<a[^>]+class="result__snippet"[^>]*>(.*?)</a>)?',
            body,
            re.I | re.S,
        )
        for href, raw_title, raw_snip in blocks[:max_results]:
            url = html.unescape(href)
            if "uddg=" in url:
                qs = parse_qs(urlsplit(url).query)
                if qs.get("uddg"):
                    url = unquote(qs["uddg"][0])
            if not url.startswith(("http://", "https://")):
                continue
            title = html.unescape(re.sub(r"<[^>]+>", "", raw_title)).strip()
            snippet = html.unescape(re.sub(r"<[^>]+>", "", raw_snip or "")).strip()
            results.append({"url": url, "title": title, "snippet": snippet})
    except Exception as exc:
        log.warning("Search query %r failed: %s", query, exc)
    return results


_US_STATES = (
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut",
    "delaware", "florida", "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa",
    "kansas", "kentucky", "louisiana", "maine", "maryland", "massachusetts", "michigan",
    "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada",
    "new-hampshire", "new-jersey", "new-mexico", "new-york", "north-carolina",
    "north-dakota", "ohio", "oklahoma", "oregon", "pennsylvania", "rhode-island",
    "south-carolina", "south-dakota", "tennessee", "texas", "utah", "vermont",
    "virginia", "washington", "west-virginia", "wisconsin", "wyoming",
)

_STATE_CRAIGSLIST: dict[str, tuple[str, ...]] = {
    "michigan": ("nmi", "muskegon", "grandrapids", "detroit"),
    "midwest": ("detroit", "chicago", "columbus"),
    "ohio": ("columbus", "cleveland", "cincinnati"),
    "indiana": ("indianapolis", "fortwayne"),
    "illinois": ("chicago", "peoria"),
    "wisconsin": ("milwaukee", "madison"),
    "texas": ("dallas", "houston", "austin"),
    "florida": ("tampa", "orlando", "miami"),
    "california": ("losangeles", "sfbay", "sandiego"),
    "new-york": ("newyork", "buffalo"),
    "pennsylvania": ("philadelphia", "pittsburgh"),
    "georgia": ("atlanta",),
    "north-carolina": ("charlotte", "raleigh"),
    "tennessee": ("nashville", "knoxville"),
    "arizona": ("phoenix",),
    "colorado": ("denver",),
    "minnesota": ("minneapolis",),
    "missouri": ("kansascity", "stlouis"),
}


_MANISTEE_LOCAL_HINTS = (
    "manistee", "onekama", "bear lake", "kaleva", "wellston", "arcadia",
    "filer", "eastlake", "copemish", "brethren", "ludington", "benzie",
    "mason county", "northern michigan", "west shore",
)


def _is_manistee_region(regions: list[str]) -> bool:
    blob = " ".join(str(r or "").lower() for r in regions)
    return any(h in blob for h in _MANISTEE_LOCAL_HINTS)


def _extract_state_slugs(regions: list[str]) -> list[str]:
    slugs: list[str] = []
    for raw in regions:
        norm = re.sub(r"[^a-z]+", "-", str(raw or "").lower()).strip("-")
        if norm in _US_STATES and norm not in slugs:
            slugs.append(norm)
        elif "midwest" in norm:
            for st in ("michigan", "ohio", "indiana", "wisconsin"):
                if st not in slugs:
                    slugs.append(st)
        else:
            for st in _US_STATES:
                if f"-{st}" in norm or norm.endswith(st):
                    if st not in slugs:
                        slugs.append(st)
            if any(h.replace(" ", "-") in norm for h in _MANISTEE_LOCAL_HINTS) and "michigan" not in slugs:
                slugs.append("michigan")
    return slugs[:3]


def _search_bing_html(client: httpx.Client, query: str, max_results: int = 10) -> list[dict[str, str]]:
    """Fallback HTML search via Bing (with ck/a base64 URL decoding) when DuckDuckGo throttles."""
    results: list[dict[str, str]] = []
    try:
        resp = client.get(
            "https://www.bing.com/search",
            params={"q": query, "count": str(max(10, max_results))},
            headers={"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"},
            follow_redirects=True,
            timeout=14.0,
        )
        if resp.status_code >= 400:
            return results
        blocks = re.findall(
            r'<li[^>]+class="b_algo"[^>]*>.*?<h2[^>]*><a[^>]+href="([^"]+)"[^>]*>(.*?)</a></h2>(.*?)</li>',
            resp.text,
            re.I | re.S,
        )
        for raw_href, raw_title, rest in blocks[:max_results]:
            href = html.unescape(raw_href)
            m = re.search(r"[?&]u=a1([A-Za-z0-9_-]+)", href)
            if m:
                b64 = m.group(1) + "=" * (-len(m.group(1)) % 4)
                try:
                    href = base64.urlsafe_b64decode(b64).decode("utf-8", errors="ignore")
                except Exception:
                    pass
            if not href.startswith(("http://", "https://")):
                continue
            title = html.unescape(re.sub(r"<[^>]+>", "", raw_title)).strip()
            p_m = re.search(r"<p[^>]*>(.*?)</p>", rest, re.I | re.S)
            snippet = html.unescape(re.sub(r"<[^>]+>", "", p_m.group(1))).strip() if p_m else ""
            results.append({"url": href, "title": title, "snippet": snippet})
    except Exception as exc:
        log.debug("Bing fallback query %r failed: %s", query, exc)
    return results


def _search_web_multi(client: httpx.Client, query: str, max_results: int = 10) -> list[dict[str, str]]:
    """Resilient multi-engine web search: tries DuckDuckGo HTML first, falls back to Bing HTML."""
    hits = _search_duckduckgo_html(client, query, max_results=max_results)
    if hits:
        return hits
    return _search_bing_html(client, query, max_results=max_results)


def _scan_businessesforsale_direct(client: httpx.Client, regions: list[str], *, max_listings: int = 12) -> list[dict[str, str]]:
    """Directly scrape BusinessesForSale.com owner-financed business listings (HTTP 200, no CAPTCHA)."""
    slugs = _extract_state_slugs(regions)
    urls = [f"https://us.businessesforsale.com/us/search/owner-financed-businesses-for-sale-in-{st}" for st in slugs[:2]]
    urls.append("https://us.businessesforsale.com/us/search/owner-financed-businesses-for-sale")
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for page_url in urls:
        if len(found) >= max_listings:
            break
        try:
            r = client.get(page_url, headers={"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"}, follow_redirects=True, timeout=14.0)
            if r.status_code >= 400:
                continue
            links = re.findall(
                r'<a[^>]+href="(https://us\.businessesforsale\.com/us/[^"]+\.aspx)"[^>]*>(.*?)</a>',
                r.text,
                re.I | re.S,
            )
            for href, raw_title in links:
                if len(found) >= max_listings:
                    break
                if "/search/" in href or href in seen:
                    continue
                title = html.unescape(re.sub(r"<[^>]+>", "", raw_title)).strip()
                if len(title) < 8:
                    continue
                seen.add(href)
                found.append({
                    "url": href,
                    "title": title,
                    "snippet": "Owner financing / seller financing available — BusinessesForSale verified owner-financed listing.",
                })
        except Exception as exc:
            log.debug("BusinessesForSale direct scan failed (%s): %s", page_url, exc)
    return found


def _scan_craigslist_direct(client: httpx.Client, regions: list[str], *, focus: str = "both", max_listings: int = 10) -> list[dict[str, str]]:
    """Directly scrape Craigslist static HTML for Land Contract & Owner-Financed real estate / businesses."""
    slugs = _extract_state_slugs(regions)
    cities: list[str] = []
    for st in slugs:
        for c in _STATE_CRAIGSLIST.get(st, ()):
            if c not in cities:
                cities.append(c)
    manistee_local = _is_manistee_region(regions)
    if manistee_local:
        for local_city in ("muskegon", "nmi"):
            if local_city in cities:
                cities.remove(local_city)
            cities.insert(0, local_city)
    if not cities:
        cities = ["nmi", "grandrapids"]
    targets: list[tuple[str, str]] = []
    for city in cities[:2]:
        if focus in ("both", "real_estate"):
            if manistee_local and city == "nmi":
                targets.append((f"https://{city}.craigslist.org/search/rea?query=manistee+land+contract", "Manistee County land contract real estate listing"))
                targets.append((f"https://{city}.craigslist.org/search/rea?query=manistee", "Manistee County real estate listing"))
            targets.append((f"https://{city}.craigslist.org/search/rea?query=land+contract", "Land contract / owner financed real estate listing"))
            targets.append((f"https://{city}.craigslist.org/search/rea?query=owner+financing", "Owner financing real estate listing"))
        if focus in ("both", "business"):
            targets.append((f"https://{city}.craigslist.org/search/bfs?query=seller+financing", "Seller financing business for sale listing"))
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for page_url, hint in targets:
        if len(found) >= max_listings:
            break
        try:
            r = client.get(page_url, headers={"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"}, follow_redirects=True, timeout=12.0)
            if r.status_code >= 400:
                continue
            items = re.findall(
                r'<li class="cl-static-search-result"[^>]*title="([^"]*)"[^>]*>.*?<a href="([^"]+)"',
                r.text,
                re.I | re.S,
            )
            for raw_title, href in items:
                if len(found) >= max_listings:
                    break
                url = html.unescape(href)
                if not url.startswith(("http://", "https://")) or url in seen:
                    continue
                title = html.unescape(raw_title).strip()
                seen.add(url)
                found.append({"url": url, "title": title, "snippet": f"{hint}: {title}"})
        except Exception as exc:
            log.debug("Craigslist direct scan failed (%s): %s", page_url, exc)
    return found


def inspect_listing_url(
    client: httpx.Client,
    url: str,
    *,
    hint_title: str = "",
    hint_snippet: str = "",
    default_region: str = "",
    verify_dns: bool = True,
) -> dict[str, Any] | None:
    """Fetch a brokerage/real-estate listing URL and extract seller-financing signals & contact."""
    clean_url = str(url or "").strip()
    if not clean_url.startswith(("http://", "https://")):
        return None
    host = (urlsplit(clean_url).hostname or "").lower().removeprefix("www.")
    page_title = ""
    page_text = ""
    raw_html = ""
    links: list[str] = []
    contact_form_url = ""
    use_browser = os.environ.get("ACQ_BROWSER_SCRAPE_ENABLED", "0").strip() == "1"
    if use_browser and browser_scraper.browser_available():
        rendered = browser_scraper.fetch_rendered_html(clean_url)
        if rendered:
            raw_html = rendered.get("html") or ""
            page_title = rendered.get("title") or ""
            _, stripped, links = _strip_html(raw_html)
            page_text = rendered.get("text") or stripped
            if rendered.get("has_form"):
                contact_form_url = rendered.get("final_url") or clean_url
    if not page_text:
        try:
            resp = client.get(clean_url, headers={"User-Agent": _UA}, follow_redirects=True, timeout=14.0)
            if resp.status_code < 400 and "text/html" in (resp.headers.get("content-type") or "").lower():
                raw_html = resp.text
                page_title, page_text, links = _strip_html(raw_html)
                if re.search(r"<form\b", raw_html, re.I):
                    contact_form_url = str(resp.url)
        except Exception as exc:
            log.debug("Could not fetch %s directly (%s); using search metadata.", clean_url, exc)
        if not page_text and browser_scraper.browser_available():
            rendered = browser_scraper.fetch_rendered_html(clean_url)
            if rendered:
                raw_html = rendered.get("html") or ""
                page_title = rendered.get("title") or ""
                _, stripped, links = _strip_html(raw_html)
                page_text = rendered.get("text") or stripped
                if rendered.get("has_form"):
                    contact_form_url = rendered.get("final_url") or clean_url

    combined = " ".join(part for part in (hint_title, page_title, hint_snippet, page_text[:12000]) if part)
    title = (hint_title or page_title or host or "Opportunity").strip()
    score, signals = score_seller_financing(combined)

    # Extract emails & phone from visible text, mailto:/tel: hrefs, and JSON-LD; crawl contact/broker pages if missing
    emails, phone = _extract_html_contacts(raw_html, links, combined)
    if (not emails or not phone) and links:
        crawled = 0
        for href in links:
            if crawled >= 3:
                break
            low = href.lower()
            if low.startswith(("mailto:", "tel:", "javascript:", "#")):
                continue
            if any(k in low for k in ("contact", "broker", "agent", "about", "inquir")):
                target = urljoin(clean_url, href)
                if (urlsplit(target).hostname or "").lower().removeprefix("www.") == host:
                    crawled += 1
                    try:
                        r2 = client.get(target, headers={"User-Agent": _UA}, follow_redirects=True, timeout=10.0)
                        if r2.status_code < 400:
                            if not contact_form_url and re.search(r"<form\b", r2.text, re.I):
                                contact_form_url = str(r2.url)
                            _, txt2, links2 = _strip_html(r2.text)
                            sub_emails, sub_phone = _extract_html_contacts(r2.text, links2, txt2)
                            if sub_emails and not emails:
                                emails = sub_emails
                            if sub_phone and not phone:
                                phone = sub_phone
                            if emails and phone:
                                break
                    except Exception:
                        pass

    best_email = ""
    email_status = "unknown"
    if emails:
        if verify_dns:
            best_email, email_status = verify.best_verified(emails)
            if not best_email:
                best_email = emails[0]
                email_status = "unknown"
        else:
            best_email = emails[0]
            email_status = "valid"
    price_m = _LABELED_PRICE_RE.search(combined) or _PRICE_RE.search(combined)
    asking_price = ("$" + price_m.group(1).strip()) if price_m else ""
    asking_num = parse_price_number(asking_price)
    cf_m = _CASHFLOW_RE.search(combined)
    cash_flow = ("$" + cf_m.group(1).strip()) if cf_m else ""
    terms_note = _extract_terms_snippet(combined)
    asset_type = _detect_asset_type(clean_url, title, combined)

    return {
        "deal_key": _canonical_key(clean_url, title),
        "title": title[:220],
        "asset_type": asset_type,
        "platform": host,
        "listing_url": clean_url,
        "location": default_region,
        "asking_price": asking_price,
        "asking_price_num": asking_num,
        "cash_flow": cash_flow,
        "terms_note": terms_note,
        "financing_score": score,
        "financing_signals": ", ".join(signals),
        "zero_down": 1 if is_zero_down(combined) else 0,
        "priority_tier": "zero_down" if is_zero_down(combined) else ("seller_financing" if score >= 35 else "standard"),
        "broker_name": "",
        "broker_email": best_email,
        "email_status": email_status,
        "broker_phone": phone,
        "contact_form_url": contact_form_url,
        "excerpt": (hint_snippet or page_text[:450]).strip(),
    }


def _active_criteria() -> dict[str, Any]:
    regions_raw = os.environ.get("ACQ_REGIONS", "Michigan, Midwest").strip() or "Michigan"
    regions = [r.strip() for r in re.split(r"[,;\n]+", regions_raw) if r.strip()]
    focus = os.environ.get("ACQ_ASSET_FOCUS", "both").strip().lower()
    if focus not in ("both", "business", "real_estate"):
        focus = "both"
    max_price_raw = os.environ.get("ACQ_MAX_PRICE", "").strip()
    max_price = parse_price_number(max_price_raw) if max_price_raw else None
    custom_urls = [
        u.strip()
        for u in re.split(r"[\s,;]+", os.environ.get("ACQ_BROKERAGE_URLS", ""))
        if u.strip().startswith(("http://", "https://"))
    ]
    custom_queries = [
        q.strip()
        for q in re.split(r"[;\n]+", os.environ.get("ACQ_CUSTOM_QUERIES", ""))
        if q.strip()
    ]
    zero_down_only = os.environ.get("ACQ_ZERO_DOWN_ONLY", "0").strip() == "1"
    return {
        "regions": regions,
        "focus": focus,
        "max_price": max_price,
        "zero_down_only": zero_down_only,
        "custom_urls": custom_urls,
        "custom_queries": custom_queries,
    }


def build_scan_queries() -> list[str]:
    crit = _active_criteria()
    if crit["custom_queries"]:
        return crit["custom_queries"]
    region = crit["regions"][0] if crit["regions"] else "Michigan"
    queries = [tpl.format(region=region) for tpl in DEFAULT_BROKERAGE_QUERIES]
    if crit["focus"] in ("both", "real_estate") and _is_manistee_region(crit["regions"]):
        queries = list(MANISTEE_REAL_ESTATE_QUERIES) + queries
    if crit["focus"] == "business":
        queries = [
            q for q in queries
            if not any(tok in q.lower() for tok in ("loopnet", "crexi", "rental property", "zillow", "realtor", "duplex", "land contract"))
        ]
    elif crit["focus"] == "real_estate":
        queries = [
            q for q in queries
            if not any(tok in q.lower() for tok in ("bizbuysell", "bizquest", "businessesforsale", "business broker", "business for sale"))
        ]
    return queries


def run_brokerage_scan(conn, *, max_queries: int = 6, max_per_query: int = 8) -> dict[str, Any]:
    """Scan configured brokerage URLs + live seller-financing queries and persist deals."""
    started = datetime.now().isoformat(timespec="seconds")
    crit = _active_criteria()
    queries = build_scan_queries()[:max(1, int(max_queries))]
    found = 0
    inserted = 0
    seen_urls: set[str] = set()

    with httpx.Client(timeout=15.0) as client:
        # 1. Scan any user-supplied brokerage/listing URLs directly
        for direct_url in crit["custom_urls"]:
            if direct_url in seen_urls:
                continue
            seen_urls.add(direct_url)
            deal = inspect_listing_url(
                client,
                direct_url,
                default_region=", ".join(crit["regions"][:2]),
            )
            if not deal:
                continue
            if crit["max_price"] and deal.get("asking_price_num") and deal["asking_price_num"] > crit["max_price"]:
                continue
            _, is_new = acq_store.upsert_deal(conn, deal)
            found += 1
            inserted += int(is_new)

        # 2. Direct live brokerage & real-estate feeds (BusinessesForSale Owner-Financed + Craigslist Land Contract)
        direct_hits: list[dict[str, str]] = []
        if crit["focus"] in ("both", "business"):
            direct_hits.extend(_scan_businessesforsale_direct(client, crit["regions"], max_listings=max_per_query + 4))
        direct_hits.extend(_scan_craigslist_direct(client, crit["regions"], focus=crit["focus"], max_listings=max_per_query))
        for hit in direct_hits:
            u = hit["url"]
            if u in seen_urls:
                continue
            seen_urls.add(u)
            deal = inspect_listing_url(
                client,
                u,
                hint_title=hit.get("title", ""),
                hint_snippet=hit.get("snippet", ""),
                default_region=", ".join(crit["regions"][:2]),
            )
            if not deal:
                continue
            if crit["focus"] != "both" and deal["asset_type"] != crit["focus"]:
                continue
            if crit["max_price"] and deal.get("asking_price_num") and deal["asking_price_num"] > crit["max_price"]:
                continue
            if crit["zero_down_only"] and not deal.get("zero_down"):
                continue
            if deal["financing_score"] < 15 and not deal["broker_email"] and not deal.get("contact_form_url"):
                continue
            _, is_new = acq_store.upsert_deal(conn, deal)
            found += 1
            inserted += int(is_new)

        # 3. Live multi-engine web search across business brokerages & real estate platforms
        for query in queries:
            hits = _search_web_multi(client, query, max_results=max_per_query)
            for hit in hits:
                u = hit["url"]
                if u in seen_urls:
                    continue
                seen_urls.add(u)
                deal = inspect_listing_url(
                    client,
                    u,
                    hint_title=hit.get("title", ""),
                    hint_snippet=hit.get("snippet", ""),
                    default_region=", ".join(crit["regions"][:2]),
                )
                if not deal:
                    continue
                if crit["focus"] != "both" and deal["asset_type"] != crit["focus"]:
                    continue
                if crit["max_price"] and deal.get("asking_price_num") and deal["asking_price_num"] > crit["max_price"]:
                    continue
                if crit["zero_down_only"] and not deal.get("zero_down"):
                    continue
                # Keep listings that clearly indicate seller financing OR have direct broker contact
                if deal["financing_score"] < 15 and not deal["broker_email"]:
                    continue
                _, is_new = acq_store.upsert_deal(conn, deal)
                found += 1
                inserted += int(is_new)

    ended = datetime.now().isoformat(timespec="seconds")
    acq_store.record_run(
        conn,
        kind="scan",
        query="; ".join(queries),
        found_count=found,
        new_count=inserted,
        outcome="ok",
        started_at=started,
        ended_at=ended,
    )
    log.info("Acquisition brokerage scan finished: %d found, %d new deals saved.", found, inserted)
    return {"found": found, "new": inserted, "queries": queries}


def import_deals_text(conn, raw_text: str, *, verify_dns: bool = True) -> dict[str, int]:
    """Import pasted listing URLs (one per line) OR CSV rows (title,url,email,phone,price,location,type,terms)."""
    text = str(raw_text or "").strip()
    if not text:
        return {"inserted": 0, "updated": 0, "imported": 0, "new": 0}
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    inserted = updated = 0

    # URL-per-line mode
    if all(ln.startswith(("http://", "https://")) for ln in lines):
        with httpx.Client(timeout=15.0) as client:
            for u in lines:
                deal = inspect_listing_url(client, u, verify_dns=verify_dns)
                if not deal:
                    continue
                _, is_new = acq_store.upsert_deal(conn, deal)
                inserted += int(is_new)
                updated += int(not is_new)
        return {"inserted": inserted, "updated": updated, "imported": inserted + updated, "new": inserted}

    # CSV mode
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        norm = {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items()}
        title = norm.get("title") or norm.get("name") or norm.get("business") or norm.get("property") or ""
        url = norm.get("url") or norm.get("listing_url") or norm.get("website") or ""
        if not title and not url:
            continue
        email = norm.get("email") or norm.get("broker_email") or ""
        email_status = "unknown"
        if email:
            email_status = verify.verify_email(email) if verify_dns else "valid"
        terms = norm.get("terms") or norm.get("terms_note") or norm.get("notes") or "Seller financing inquiry"
        score, signals = score_seller_financing(f"{title} {terms}")
        price = norm.get("price") or norm.get("asking_price") or ""
        deal = {
            "deal_key": _canonical_key(url, title),
            "title": title or url,
            "asset_type": "real_estate" if "real" in (norm.get("type") or norm.get("asset_type") or "").lower() else "business",
            "platform": (urlsplit(url).hostname or "manual").lower().removeprefix("www.") if url else "manual",
            "listing_url": url,
            "location": norm.get("location") or norm.get("city") or "",
            "asking_price": price,
            "asking_price_num": parse_price_number(price),
            "cash_flow": norm.get("cash_flow") or norm.get("noi") or "",
            "terms_note": terms,
            "financing_score": max(score, 85 if is_zero_down(f"{title} {terms}") else 50),
            "financing_signals": ", ".join(signals) or "manual target",
            "zero_down": 1 if is_zero_down(f"{title} {terms}") else 0,
            "priority_tier": "zero_down" if is_zero_down(f"{title} {terms}") else ("seller_financing" if score >= 35 else "standard"),
            "broker_name": norm.get("broker") or norm.get("broker_name") or "",
            "broker_email": email,
            "email_status": email_status,
            "broker_phone": norm.get("phone") or norm.get("broker_phone") or "",
            "contact_form_url": norm.get("contact_form_url") or norm.get("form_url") or "",
            "excerpt": terms,
        }
        _, is_new = acq_store.upsert_deal(conn, deal)
        inserted += int(is_new)
        updated += int(not is_new)
    return {"inserted": inserted, "updated": updated, "imported": inserted + updated, "new": inserted}
