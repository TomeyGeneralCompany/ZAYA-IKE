"""30-Day Acquisition Due-Diligence Checklist & Financial Red-Flag Auditor."""

from __future__ import annotations

import re
from typing import Any

from acquisitions import underwriter

DEFAULT_CHECKLIST: tuple[tuple[str, str], ...] = (
    ("nda_tax_returns", "Signed NDA & 3 Years Business Tax Returns + P&L"),
    ("bank_reconcile", "Trailing 12-Month Bank Statements Reconciled Against P&L"),
    ("lease_review", "Lease Assignment, Landlord Approval & Remaining Term (>= 3 yrs)"),
    ("ucc_tax_liens", "UCC-1 Lien Search, State Tax Clearance & Pending Litigation Check"),
    ("assets_verify", "Physical Equipment, Vehicle & Inventory Verification"),
    ("customer_conc", "Customer Concentration Review (No Single Client > 25% Revenue)"),
    ("key_staff", "Key Employee / Manager Retention & Post-Close Role Confirmation"),
    ("counsel_note", "Seller-Carry Promissory Note & Non-Recourse Security Agreement (Attorney)"),
    ("entity_bank", "Acquisition LLC / EIN, Separate Bank Account & Insurance Binder"),
    ("closing_train", "Final Closing Statement, Bill of Sale & 30-Day Seller Transition Plan"),
)

_RED_FLAG_RULES: tuple[tuple[str, str, int, str], ...] = (
    (
        "declining_revenue",
        r"\b(declin(?:ing|ed)\s+(?:revenue|sales|income)|revenue\s+(?:down|dropped|fell)\s+(?:[1-9][0-9]|[1-9])%|down\s+[1-9][0-9]%\s+yoy|shrinking\s+sales)\b",
        28,
        "Revenue or sales trend appears to be declining — verify trailing 12-month bank deposits before signing.",
    ),
    (
        "customer_concentration",
        r"\b((?:one|single|1|top)\s+(?:customer|client|account)\s+(?:is|accounts\s+for|makes\s+up|represents)?\s*(?:over\s+)?(?:[3-9][0-9]|2[5-9])%|major\s+client\s+leaving|sole\s+contract)\b",
        25,
        "High customer concentration detected — structure seller-note clawback or earn-out protection if top client leaves.",
    ),
    (
        "lease_risk",
        r"\b(month[\s-]+to[\s-]+month\s+lease|lease\s+expir(?:es|ing)\s+in\s+(?:[1-9]|1[0-8])\s+months|no\s+lease\s+renewal|landlord\s+(?:will\s+not|refuses\s+to)\s+renew)\b",
        26,
        "Short or unstable lease term — require landlord assignment & multi-year renewal option as a closing contingency.",
    ),
    (
        "liens_taxes_lawsuit",
        r"\b(tax\s+lien|irs\s+lien|back\s+taxes|unpaid\s+payroll\s+tax|pending\s+lawsuit|litigation|ucc\s+lien|judgment\s+against)\b",
        30,
        "Potential tax lien, UCC encumbrance, or litigation mentioned — demand full lien payoff at closing & state tax clearance.",
    ),
    (
        "owner_dependent",
        r"\b(owner\s+works\s+(?:5[0-9]|6[0-9]|7[0-9]|8[0-9])\s*(?:hours|hrs)|owner\s+is\s+the\s+only\s+(?:technician|mechanic|salesperson)|no\s+employees|key[\s-]+man\s+risk)\b",
        20,
        "Heavy owner-dependency detected — budget a replacement operator salary into DSCR so you don't buy yourself another job.",
    ),
    (
        "deferred_maintenance",
        r"\b(needs\s+(?:new\s+)?roof|deferred\s+maintenance|equipment\s+(?:needs\s+repair|broken|outdated)|major\s+capex|code\s+violation)\b",
        18,
        "Deferred maintenance or capex risk — price repair reserve directly into seller-note reduction or seller credit.",
    ),
    (
        "unverified_cash",
        r"\b(unreported\s+cash|cash\s+under\s+the\s+table|off\s+the\s+books|no\s+tax\s+returns|books\s+not\s+available)\b",
        24,
        "Unverifiable off-the-books cash claimed — never pay for cash flow that cannot be verified on bank statements or tax returns.",
    ),
)

_POSITIVE_RULES: tuple[tuple[str, str], ...] = (
    (r"\b(general\s+manager|manager\s+in\s+place|absentee[\s-]+run|semi[\s-]+absentee|runs\s+without\s+owner)\b", "Manager / absentee-friendly operating structure noted."),
    (r"\b(recurring\s+revenue|monthly\s+contracts|long[\s-]+term\s+leases|9[0-9]%\s+occupancy|high\s+occupancy)\b", "Recurring revenue / strong occupancy supports reliable seller-note payments."),
    (r"\b(clean\s+books|sba\s+pre[\s-]?qualified|audited\s+financials|3\s+years\s+tax\s+returns)\b", "Verifiable financials / tax returns available."),
)


def extract_text_from_upload(filename: str, raw_bytes: bytes) -> str:
    """Extract readable text from uploaded TXT, CSV, or PDF financials without fragile dependencies."""
    low = str(filename or "").lower()
    if low.endswith(".pdf") or raw_bytes.startswith(b"%PDF-"):
        # Extract printable ASCII/UTF-8 text streams from simple PDFs; fallback cleanly
        chunks = re.findall(rb"\(([^()]{3,300})\)", raw_bytes)
        decoded = " ".join(c.decode("latin-1", errors="ignore") for c in chunks)
        decoded = re.sub(r"\\[nrt]", " ", decoded)
        decoded = re.sub(r"\s+", " ", decoded).strip()
        if len(decoded) >= 40:
            return decoded[:20000]
    return raw_bytes.decode("utf-8", errors="ignore")[:20000]


def audit_financial_text(deal: dict[str, Any], raw_text: str) -> dict[str, Any]:
    """Run deterministic financial, lease, lien, and absentee-owner red-flag audit on a deal + financial summary."""
    blob = f"{deal.get('title', '')}\n{deal.get('terms_note', '')}\n{deal.get('excerpt', '')}\n{raw_text or ''}"
    uw = underwriter.underwrite_deal(deal)

    risk_score = 0
    red_flags: list[str] = []
    positives: list[str] = []

    for _, pattern, weight, message in _RED_FLAG_RULES:
        if re.search(pattern, blob, re.I):
            risk_score += weight
            red_flags.append(message)

    for pattern, pos_msg in _POSITIVE_RULES:
        if re.search(pattern, blob, re.I):
            positives.append(pos_msg)

    # Check numeric multi-year revenue drop if two explicit yearly figures appear (e.g. "2024: $400,000 ... 2025: $310,000")
    yr_vals = re.findall(r"(202[0-9])\s*(?:revenue|sales|gross)?\s*[:=\-]?\s*\$\s*([0-9,]+(?:\.[0-9]+)?\s*[mk]?)", blob, re.I)
    if len(yr_vals) >= 2:
        parsed = []
        for yr, amt in yr_vals:
            val = underwriter.parse_money(amt)
            if val:
                parsed.append((int(yr), val))
        parsed.sort(key=lambda x: x[0])
        if len(parsed) >= 2 and parsed[-1][0] > parsed[-2][0] and parsed[-2][1] > 0:
            pct_chg = ((parsed[-1][1] - parsed[-2][1]) / parsed[-2][1]) * 100.0
            if pct_chg <= -10.0:
                risk_score += 25
                red_flags.append(
                    f"Year-over-year revenue dropped {abs(pct_chg):.1f}% ({parsed[-2][0]}: ${parsed[-2][1]:,} -> {parsed[-1][0]}: ${parsed[-1][1]:,})."
                )
            elif pct_chg >= 5.0:
                positives.append(
                    f"Revenue grew +{pct_chg:.1f}% ({parsed[-2][0]}: ${parsed[-2][1]:,} -> {parsed[-1][0]}: ${parsed[-1][1]:,})."
                )

    # Underwriting debt-coverage check
    if uw["verdict"] == "OVERPRICED":
        risk_score += 30
        red_flags.append(
            f"0%-down DSCR is {uw['dscr']:.2f}x (below 1.0x) — monthly seller note (${uw['monthly_payment']:,}/mo) exceeds cash flow (${uw['monthly_cash_flow']:,}/mo). Renegotiate price or stretch amortization."
        )
    elif uw["verdict"] == "MARGINAL":
        risk_score += 12
        red_flags.append(
            f"Tight 0%-down DSCR ({uw['dscr']:.2f}x) — little cushion if sales dip or an operator salary is added."
        )
    elif uw["verdict"] == "CASH_FLOW_POSITIVE":
        positives.append(
            f"Strong Day-1 Cash Flow: 0%-down DSCR {uw['dscr']:.2f}x (+${uw['monthly_net']:,}/mo net after seller note)."
        )

    risk_score = min(100, risk_score)
    if risk_score >= 45 or uw["verdict"] == "OVERPRICED":
        verdict = "RED_FLAG"
    elif risk_score >= 20:
        verdict = "CAUTION"
    else:
        verdict = "PASS"

    dont_forget = [
        "Verify trailing 12-month bank statements match P&L deposits penny-for-penny.",
        "Run UCC-1 & state tax clearance search before wiring or signing binding closing docs.",
        "Ensure seller-carry promissory note is non-recourse to Tomey General Company's other subsidiaries.",
    ]
    return {
        "verdict": verdict,
        "risk_score": risk_score,
        "red_flags": red_flags,
        "positives": positives,
        "dont_forget": dont_forget,
        "dscr": uw["dscr"],
    }
