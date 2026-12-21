"""Deterministic Real Estate & Land Property Auction Underwriter.

Evaluates Michigan tax-foreclosure, $1 / no-minimum re-offer, Land Bank,
Michigan DNR land, HUD Home Store, sheriff sale, and private auction lots for:
- $1 / ultra-cheap raw-dirt & dilapidated-property steals ("a dilapidated shithole is still property")
- Interest / Competition classification (Ghost = 0 eyeballs, Low = virtually nobody, Moderate, Crowded)
- Flip (70% ARV rule) & Buy-and-Hold Rental (PM vs. self-managed cap rate)
"""
from __future__ import annotations

import os
from typing import Any


INTEREST_LEVELS = ("ghost", "low", "moderate", "crowded")


def classify_interest(
    *,
    bid_count: int = 0,
    watcher_count: int = 0,
    explicit_interest: str = "",
) -> str:
    """Classify competition/eyeballs:
    - ghost:    literally nobody looking (0 bids and <= 2 watchers)
    - low:      virtually nobody looking (<= 1 bid and <= 10 watchers)
    - moderate: some active eyes (2-5 bids or 11-24 watchers)
    - crowded:  bidding war / heavy eyeballs (6+ bids or 25+ watchers)
    """
    exp = (explicit_interest or "").strip().lower()
    if exp in INTEREST_LEVELS:
        return exp
    bids = max(0, int(bid_count or 0))
    watchers = max(0, int(watcher_count or 0))
    if bids == 0 and watchers <= 2:
        return "ghost"
    if bids <= 1 and watchers <= 10:
        return "low"
    if bids <= 5 and watchers <= 24:
        return "moderate"
    return "crowded"


def is_dollar_or_nomin_auction(
    *,
    opening_bid: float = 0.0,
    current_bid: float = 0.0,
    title: str = "",
    summary: str = "",
    auction_type: str = "",
) -> bool:
    """Return True if this is a $1 / ultra-cheap ($<=500) or no-minimum re-offer property auction."""
    active = max(0.0, float(current_bid or 0.0), float(opening_bid or 0.0))
    if 0.0 < active <= 500.0:
        return True
    blob = f"{title} {summary} {auction_type}".lower()
    return any(
        kw in blob
        for kw in (
            "$1 ", "$1.", "1 dollar", "one dollar", "no minimum", "no-minimum",
            "no reserve", "re-offer", "reoffer", "leftover", "side lot", "land bank",
            "minimum bid $100", "minimum bid $50", "starting at $1",
        )
    )


def auction_assumptions() -> dict[str, float]:
    """Return configurable real estate auction underwriting assumptions."""
    def _f(name: str, default: float, lo: float, hi: float) -> float:
        try:
            v = float(str(os.environ.get(name, str(default)) or str(default)).strip())
        except ValueError:
            v = default
        return max(lo, min(hi, v))

    return {
        "flip_arv_pct": _f("AUCTION_FLIP_ARV_PCT", 0.70, 0.50, 0.85),
        "closing_cost_pct": _f("AUCTION_CLOSING_PCT", 0.06, 0.01, 0.15),
        "quiet_title_reserve": _f("AUCTION_QUIET_TITLE_USD", 3500.0, 0.0, 20000.0),
        "target_cap_rate_pct": _f("AUCTION_TARGET_CAP_PCT", 10.0, 4.0, 25.0),
        "pm_fee_pct": _f("ACQ_PM_FEE_PCT", 10.0, 0.0, 30.0),
        "opex_pct": _f("ACQ_RE_OPEX_PCT", 30.0, 10.0, 65.0),
        "buyer_premium_pct": _f("AUCTION_BUYER_PREMIUM_PCT", 5.0, 0.0, 15.0),
    }


def underwrite_auction_lot(
    *,
    opening_bid: float = 0.0,
    current_bid: float = 0.0,
    estimated_arv: float = 0.0,
    estimated_rehab: float = 0.0,
    monthly_rent_est: float = 0.0,
    auction_type: str = "tax_foreclosure",
    property_type: str = "single_family",
    buyer_premium_pct: float | None = None,
    county: str = "",
    bid_count: int = 0,
    watcher_count: int = 0,
    interest_level: str = "",
    title: str = "",
    summary: str = "",
) -> dict[str, Any]:
    """Compute Flip Max Bid, Rental Max Bid, Cap Rate, Interest/Competition, $1 Flag & 0-100 Deal Score."""
    cfg = auction_assumptions()
    premium_pct = cfg["buyer_premium_pct"] if buyer_premium_pct is None else max(0.0, min(20.0, float(buyer_premium_pct)))
    active_bid = max(0.0, float(current_bid or 0.0), float(opening_bid or 0.0))
    arv = max(0.0, float(estimated_arv or 0.0))
    rehab = max(0.0, float(estimated_rehab or 0.0))
    rent = max(0.0, float(monthly_rent_est or 0.0))
    atype = (auction_type or "tax_foreclosure").strip().lower()
    ptype = (property_type or "single_family").strip().lower()

    interest = classify_interest(
        bid_count=bid_count,
        watcher_count=watcher_count,
        explicit_interest=interest_level,
    )
    dollar_flag = is_dollar_or_nomin_auction(
        opening_bid=opening_bid,
        current_bid=current_bid,
        title=title,
        summary=summary,
        auction_type=atype,
    )

    quiet_title = cfg["quiet_title_reserve"] if ("tax" in atype or "dollar" in atype) else 0.0
    buyer_premium_on_bid = round(active_bid * (premium_pct / 100.0), 2)
    closing_est = round(max(450.0 if dollar_flag else 1200.0, active_bid * cfg["closing_cost_pct"]), 2) if active_bid > 0 else 1200.0

    # Flip 70% Rule Max Bid
    flip_max_bid = 0.0
    flip_est_profit = 0.0
    flip_roi_pct = 0.0
    if arv > 0:
        gross_ceiling = arv * cfg["flip_arv_pct"] - rehab - quiet_title - (arv * cfg["closing_cost_pct"])
        flip_max_bid = round(max(0.0, gross_ceiling / (1.0 + premium_pct / 100.0)), 2)
        all_in = active_bid + buyer_premium_on_bid + rehab + quiet_title + closing_est
        if active_bid > 0 and all_in > 0:
            sell_costs = arv * 0.08
            flip_est_profit = round(arv - sell_costs - all_in, 2)
            flip_roi_pct = round((flip_est_profit / all_in) * 100.0, 1)

    # Buy-and-Hold Rental Underwriting
    annual_gross_rent = round(rent * 12.0, 2)
    pm_noi = round(annual_gross_rent * (1.0 - (cfg["opex_pct"] + cfg["pm_fee_pct"]) / 100.0), 2) if rent > 0 else 0.0
    self_noi = round(annual_gross_rent * (1.0 - cfg["opex_pct"] / 100.0), 2) if rent > 0 else 0.0

    rental_max_bid = 0.0
    pm_cap_rate_pct = 0.0
    self_cap_rate_pct = 0.0
    if pm_noi > 0:
        target_cap = cfg["target_cap_rate_pct"] / 100.0
        total_rental_ceiling = (pm_noi / target_cap) - rehab - quiet_title
        rental_max_bid = round(max(0.0, total_rental_ceiling / (1.0 + premium_pct / 100.0)), 2)
        all_in_rental = active_bid + buyer_premium_on_bid + rehab + quiet_title + closing_est
        if active_bid > 0 and all_in_rental > 0:
            pm_cap_rate_pct = round((pm_noi / all_in_rental) * 100.0, 2)
            self_cap_rate_pct = round((self_noi / all_in_rental) * 100.0, 2)

    recommended_max_bid = round(max(flip_max_bid, rental_max_bid), 2)
    equity_spread_pct = 0.0
    if arv > 0 and active_bid > 0:
        equity_spread_pct = round(((arv - (active_bid + rehab + quiet_title)) / arv) * 100.0, 1)

    # Risk / Strategy Notes (keeps dilapidated & raw dirt notes practical rather than blocking)
    risk_flags: list[str] = []
    if "tax" in atype or "dollar" in atype:
        risk_flags.append(f"Tax/No-Min Deed: budget ~${quiet_title:,.0f} for quiet-title if financing/reselling (optional for raw land hold)")
    if "sheriff" in atype:
        risk_flags.append("Michigan Sheriff Sale: verify 6-month (or 12-month) statutory redemption period & senior liens")
    if ptype in ("single_family", "multi_family", "commercial", "dilapidated_fixer"):
        risk_flags.append("Dilapidated/As-Is OK: confirm back water/demo liens & roof/lot value before bidding")
    if ptype in ("vacant_land", "acreage"):
        risk_flags.append("Raw Dirt: check county GIS parcel map, road access & annual taxes")
    if interest == "crowded":
        risk_flags.append(f"Crowded auction ({bid_count} bids / {watcher_count} watchers) — likely bidding war")
    if active_bid > 0 and recommended_max_bid > 0 and active_bid > recommended_max_bid and not dollar_flag:
        risk_flags.append(f"Current bid (${active_bid:,.0f}) exceeds underwritten ceiling (${recommended_max_bid:,.0f})")

    # Deal Score (0-100) — explicitly rewards $1/ultra-cheap bids + ghost/zero-interest properties!
    score = 46
    if 0 < active_bid <= 100:
        score += 28
    elif 100 < active_bid <= 500:
        score += 22
    elif dollar_flag:
        score += 18

    if interest == "ghost":
        score += 16
    elif interest == "low":
        score += 10
    elif interest == "crowded":
        score -= 18

    if arv > 0 and active_bid > 0:
        if active_bid <= recommended_max_bid * 0.70 and recommended_max_bid > 0:
            score += 22
        elif active_bid <= recommended_max_bid and recommended_max_bid > 0:
            score += 14
        elif active_bid > recommended_max_bid * 1.15 and recommended_max_bid > 0 and not dollar_flag:
            score -= 20
        if equity_spread_pct >= 35.0:
            score += 8
    if pm_cap_rate_pct >= 12.0:
        score += 8
    elif pm_cap_rate_pct >= 9.0:
        score += 4

    county_low = (county or "").lower()
    if "manistee" in county_low:
        score += 10
    elif any(c in county_low for c in ("mason", "benzie", "lake", "wexford", "grand traverse", "oceana")):
        score += 5
    score = max(5, min(100, int(round(score))))

    if dollar_flag and interest == "ghost":
        verdict = "$1 / NO-MIN STEAL · ZERO INTEREST"
    elif dollar_flag and interest == "low":
        verdict = "$1 / ULTRA-CHEAP · LOW INTEREST"
    elif dollar_flag:
        verdict = "$1 / NO-MIN LOT (WATCH BIDS)"
    elif recommended_max_bid > 0 and active_bid > 0:
        if active_bid <= recommended_max_bid * 0.85:
            verdict = "STRONG BID"
        elif active_bid <= recommended_max_bid:
            verdict = "BID UP TO CAP"
        else:
            verdict = "OVERPRICED / PASS"
    elif interest == "ghost" and active_bid > 0 and active_bid <= 5000:
        verdict = "OVERLOOKED DIRT / FIXER"
    else:
        verdict = "ENTER ARV OR RENT TO UNDERWRITE"

    return {
        "active_bid": round(active_bid, 2),
        "buyer_premium_pct": round(premium_pct, 2),
        "quiet_title_reserve": round(quiet_title, 2),
        "flip_max_bid": flip_max_bid,
        "flip_est_profit": flip_est_profit,
        "flip_roi_pct": flip_roi_pct,
        "rental_max_bid": rental_max_bid,
        "pm_noi_annual": pm_noi,
        "self_noi_annual": self_noi,
        "pm_cap_rate_pct": pm_cap_rate_pct,
        "self_cap_rate_pct": self_cap_rate_pct,
        "recommended_max_bid": recommended_max_bid,
        "equity_spread_pct": equity_spread_pct,
        "interest_level": interest,
        "is_dollar_auction": dollar_flag,
        "deal_score": score,
        "verdict": verdict,
        "risk_flags": risk_flags,
    }
