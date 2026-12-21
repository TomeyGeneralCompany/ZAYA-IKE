"""Zero-down seller-financing cash-flow underwriter & Subsidiary Fold-In vs. Standalone advisor."""

from __future__ import annotations

import os
import re
from typing import Any


def parse_money(raw: Any) -> int | None:
    """Parse dollar amounts like '$450,000', '$125k', '$1.4M', or numeric values into USD integer."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = int(round(raw))
        return val if val > 0 else None
    s = str(raw).strip().lower().replace("$", "").replace(",", "").strip()
    if not s:
        return None
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*([mk])?\b", s)
    if not m:
        return None
    num = float(m.group(1))
    suffix = m.group(2) or ""
    if suffix == "m":
        num *= 1_000_000
    elif suffix == "k":
        num *= 1_000
    val = int(round(num))
    return val if val > 0 else None


def monthly_amortized_payment(principal: float, annual_rate_pct: float, term_years: int) -> float:
    """Standard fixed-rate monthly debt service payment."""
    if principal <= 0 or term_years <= 0:
        return 0.0
    n = int(term_years) * 12
    r = (float(annual_rate_pct) / 100.0) / 12.0
    if r <= 0:
        return principal / n
    factor = (1.0 + r) ** n
    return principal * (r * factor) / (factor - 1.0)



def pm_partner_settings() -> dict[str, Any]:
    """Return active Property Management partner & Manistee County rental operating assumptions."""
    partner = os.environ.get("ACQ_PM_PARTNER", "West Shore Property Management").strip() or "West Shore Property Management"
    try:
        pm_fee_pct = max(0.0, min(30.0, float(os.environ.get("ACQ_PM_FEE_PCT", "10.0") or "10.0")))
    except ValueError:
        pm_fee_pct = 10.0
    try:
        opex_pct = max(0.0, min(65.0, float(os.environ.get("ACQ_RE_OPEX_PCT", "30.0") or "30.0")))
    except ValueError:
        opex_pct = 30.0
    return {
        "pm_partner": partner,
        "pm_fee_pct": round(pm_fee_pct, 2),
        "opex_pct": round(opex_pct, 2),
    }


def underwrite_real_estate_rental(
    deal: dict[str, Any],
    *,
    monthly_payment: float,
    cash_flow_annual: int | None,
    pm_partner: str | None = None,
    pm_fee_pct: float | None = None,
    opex_pct: float | None = None,
) -> dict[str, Any]:
    """Dual rental pro-forma comparing Third-Party Property Management (e.g. West Shore PM) vs. Self-Managed."""
    cfg = pm_partner_settings()
    partner = (pm_partner or cfg["pm_partner"]).strip() or "West Shore Property Management"
    fee_pct = cfg["pm_fee_pct"] if pm_fee_pct is None else max(0.0, min(30.0, float(pm_fee_pct)))
    op_pct = cfg["opex_pct"] if opex_pct is None else max(0.0, min(65.0, float(opex_pct)))

    if not cash_flow_annual or cash_flow_annual <= 0:
        return {
            "pm_partner": partner,
            "pm_fee_pct": fee_pct,
            "opex_pct": op_pct,
            "has_rent_data": False,
            "basis": "missing",
            "monthly_gross_or_noi": 0,
            "monthly_opex_reserve": 0,
            "monthly_pm_fee": 0,
            "managed_noi_monthly": 0,
            "managed_monthly_net": 0,
            "managed_dscr": 0.0,
            "self_managed_noi_monthly": 0,
            "self_managed_monthly_net": 0,
            "self_managed_dscr": 0.0,
            "annual_pm_savings_inhouse": 0,
        }

    raw_cf = str(deal.get("cash_flow") or "").lower()
    raw_terms = str(deal.get("terms_note") or "").lower()
    is_gross_rent = any(k in raw_cf for k in ("rent", "gross")) or ("gross rent" in raw_terms)
    monthly_in = float(cash_flow_annual) / 12.0
    if is_gross_rent:
        monthly_opex = monthly_in * (op_pct / 100.0)
        monthly_pm_fee = monthly_in * (fee_pct / 100.0)
        self_noi = max(0.0, monthly_in - monthly_opex)
        managed_noi = max(0.0, self_noi - monthly_pm_fee)
        basis = "gross_rent"
    else:
        monthly_opex = 0.0
        monthly_pm_fee = monthly_in * (fee_pct / 100.0)
        self_noi = monthly_in
        managed_noi = max(0.0, monthly_in - monthly_pm_fee)
        basis = "reported_noi"

    annual_debt = float(monthly_payment) * 12.0
    managed_net = managed_noi - float(monthly_payment)
    self_net = self_noi - float(monthly_payment)
    managed_dscr = round((managed_noi * 12.0) / annual_debt, 2) if annual_debt > 0 else 0.0
    self_dscr = round((self_noi * 12.0) / annual_debt, 2) if annual_debt > 0 else 0.0
    return {
        "pm_partner": partner,
        "pm_fee_pct": fee_pct,
        "opex_pct": op_pct,
        "has_rent_data": True,
        "basis": basis,
        "monthly_gross_or_noi": int(round(monthly_in)),
        "monthly_opex_reserve": int(round(monthly_opex)),
        "monthly_pm_fee": int(round(monthly_pm_fee)),
        "managed_noi_monthly": int(round(managed_noi)),
        "managed_monthly_net": int(round(managed_net)),
        "managed_dscr": managed_dscr,
        "self_managed_noi_monthly": int(round(self_noi)),
        "self_managed_monthly_net": int(round(self_net)),
        "self_managed_dscr": self_dscr,
        "annual_pm_savings_inhouse": int(round(monthly_pm_fee * 12.0)),
    }


def underwrite_deal(
    deal: dict[str, Any],
    *,
    annual_rate_pct: float | None = None,
    term_years: int | None = None,
    down_pct: float = 0.0,
) -> dict[str, Any]:
    """Underwrite a listing assuming zero-down (or custom down %) seller financing.

    Returns asking_price_num, cash_flow_num (annual), monthly_payment, monthly_cash_flow,
    monthly_net, dscr, cash_flow_positive, verdict, and 5/7/10-year payment schedule.
    """
    rate = float(annual_rate_pct if annual_rate_pct is not None else (os.environ.get("ACQ_NOTE_RATE_PCT", "7.0") or "7.0"))
    years = int(term_years if term_years is not None else (os.environ.get("ACQ_NOTE_YEARS", "10") or "10"))
    rate = max(0.0, min(25.0, rate))
    years = max(1, min(30, years))

    price = deal.get("asking_price_num") or parse_money(deal.get("asking_price"))
    stored_cf = deal.get("cash_flow_num")
    cf_annual = stored_cf if stored_cf else parse_money(deal.get("cash_flow"))
    # Only annualize when parsed from a monthly string (never double-multiply an already-annualized cash_flow_num)
    cf_raw_str = str(deal.get("cash_flow") or "").lower()
    if cf_annual and not stored_cf and ("/mo" in cf_raw_str or "month" in cf_raw_str):
        cf_annual *= 12

    if not price:
        return {
            "asking_price_num": None,
            "cash_flow_num": cf_annual,
            "financed_amount": 0,
            "rate_pct": rate,
            "term_years": years,
            "monthly_payment": 0,
            "monthly_cash_flow": int(round(cf_annual / 12.0)) if cf_annual else 0,
            "monthly_net": 0,
            "dscr": 0.0,
            "cash_flow_positive": False,
            "verdict": "NEEDS_FINANCIALS",
            "schedules": {},
        }

    financed = max(0.0, float(price) * (1.0 - max(0.0, min(0.95, float(down_pct))) / 100.0))
    pmt = monthly_amortized_payment(financed, rate, years)
    schedules = {
        f"{yr}yr": int(round(monthly_amortized_payment(financed, rate, yr)))
        for yr in (5, 7, 10)
    }

    if not cf_annual:
        return {
            "asking_price_num": int(price),
            "cash_flow_num": None,
            "financed_amount": int(round(financed)),
            "rate_pct": rate,
            "term_years": years,
            "monthly_payment": int(round(pmt)),
            "monthly_cash_flow": 0,
            "monthly_net": 0,
            "dscr": 0.0,
            "cash_flow_positive": False,
            "verdict": "NEEDS_FINANCIALS",
            "schedules": schedules,
        }

    monthly_cf = cf_annual / 12.0
    monthly_net = monthly_cf - pmt
    annual_debt = pmt * 12.0
    dscr = round(cf_annual / annual_debt, 2) if annual_debt > 0 else 0.0

    if dscr >= 1.25 and monthly_net > 0:
        verdict = "CASH_FLOW_POSITIVE"
        positive = True
    elif dscr >= 1.0 and monthly_net >= 0:
        verdict = "MARGINAL"
        positive = False
    else:
        verdict = "OVERPRICED"
        positive = False

    result = {
        "asking_price_num": int(price),
        "cash_flow_num": int(cf_annual),
        "financed_amount": int(round(financed)),
        "rate_pct": rate,
        "term_years": years,
        "monthly_payment": int(round(pmt)),
        "monthly_cash_flow": int(round(monthly_cf)),
        "monthly_net": int(round(monthly_net)),
        "dscr": dscr,
        "cash_flow_positive": positive,
        "verdict": verdict,
        "schedules": schedules,
    }
    if str(deal.get("asset_type") or "").strip().lower() == "real_estate":
        result["rental_proforma"] = underwrite_real_estate_rental(
            deal,
            monthly_payment=pmt,
            cash_flow_annual=int(cf_annual),
        )
    return result


def _tokenize_industry(text: str) -> set[str]:
    stop = {"the", "and", "for", "with", "sale", "business", "llc", "inc", "company", "services", "service", "seller", "financing"}
    words = re.findall(r"[a-z]{3,}", str(text or "").lower())
    return {w for w in words if w not in stop}


def analyze_structure(deal: dict[str, Any], subsidiaries: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare folding a target acquisition into an existing subsidiary vs. running it as a standalone LLC."""
    deal_blob = " ".join(
        str(deal.get(k) or "") for k in ("title", "asset_type", "terms_note", "excerpt")
    )
    deal_tokens = _tokenize_industry(deal_blob)
    is_real_estate = str(deal.get("asset_type") or "") == "real_estate"
    price = deal.get("asking_price_num") or parse_money(deal.get("asking_price")) or 0

    best_match = None
    best_overlap = 0
    for sub in subsidiaries:
        if str(sub.get("status") or "active").lower() != "active":
            continue
        sub_tokens = _tokenize_industry(f"{sub.get('name', '')} {sub.get('industry', '')} {sub.get('notes', '')}")
        overlap = len(deal_tokens & sub_tokens)
        if overlap > best_overlap:
            best_overlap = overlap
            best_match = sub

    # Real estate or high-liability / >$350k deals generally benefit from standalone LLC ring-fencing
    if is_real_estate:
        pm_cfg = pm_partner_settings()
        pm_name = pm_cfg["pm_partner"]
        recommendation = "RUN_STANDALONE"
        headline = f"Standalone Property LLC + Day-1 Lease-Up via {pm_name} ({pm_cfg['pm_fee_pct']:.0f}% fee)"
        matched_name = best_match["name"] if best_match else pm_name
    elif best_match and best_overlap >= 1 and (price == 0 or price <= 500_000):
        sub_net = int(best_match.get("monthly_revenue") or 0) - int(best_match.get("monthly_expenses") or 0)
        sub_auto = int(best_match.get("autonomy_score") or 5)
        if sub_net >= 0 and sub_auto >= 6:
            recommendation = "FOLD_INTO_SUBSIDIARY"
            headline = f"Fold into {best_match['name']} (Synergy Match)"
            matched_name = best_match["name"]
        else:
            recommendation = "RUN_STANDALONE"
            headline = f"Keep Standalone until {best_match['name']} hits higher autonomy/profit"
            matched_name = best_match["name"]
    else:
        recommendation = "RUN_STANDALONE"
        headline = "Run as Standalone Operating Subsidiary LLC"
        matched_name = best_match["name"] if best_match else ""

    fold_pros = [
        f"Share existing crew, equipment, insurance & back-office with {matched_name or 'an operating subsidiary'} immediately.",
        "Faster cross-selling to existing customers and lower duplicate overhead/accounting fees.",
        "Existing subsidiary manager can absorb day-to-day ops so you stay hands-off.",
    ]
    fold_cons = [
        "Exposes the existing subsidiary's cash reserves and assets to the new deal's liabilities and seller note.",
        "Harder to spin off or sell the acquired business cleanly later without untangling books.",
    ]
    pm_cfg = pm_partner_settings()
    if is_real_estate:
        standalone_pros = [
            "Strict liability ring-fencing: Michigan Land Contract & tenant liability stay isolated inside a dedicated single-asset Property LLC.",
            f"Immediate lease-up: hand marketing, tenant screening & rent collection to {pm_cfg['pm_partner']} ({pm_cfg['pm_fee_pct']:.0f}% fee) while you build in-house leasing infrastructure.",
            "Clean standalone rental P&L makes refinancing, portfolio scaling, or transitioning to self-management seamless later.",
        ]
    else:
        standalone_pros = [
            "Strict liability ring-fencing: seller note & lawsuits stay isolated from Tomey General Company and sibling LLCs.",
            "Clean standalone P&L makes future refinancing, SBA buyout, or resale effortless.",
            "Easy to install an independent general manager paid on store-level profit share.",
        ]
    standalone_cons = [
        "Requires separate EIN, bank account, bookkeeping ledger, and initial manager/operator setup.",
        "Less immediate cost-sharing on shared vehicles, software, or administrative overhead.",
    ]

    return {
        "recommendation": recommendation,
        "headline": headline,
        "matched_subsidiary": matched_name,
        "fold_pros": fold_pros,
        "fold_cons": fold_cons,
        "standalone_pros": standalone_pros,
        "standalone_cons": standalone_cons,
    }
