"""Holding-Company Seller-Note Ledger, Cash Sweep & Management-by-Exception Guardrails."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from acquisitions import store as acq_store


def _days_until_due_day(due_day: int, today: date | None = None) -> int:
    t = today or date.today()
    d = max(1, min(28, int(due_day)))
    this_month = date(t.year, t.month, d)
    if this_month >= t:
        return (this_month - t).days
    # Next month
    ny, nm = (t.year + 1, 1) if t.month == 12 else (t.year, t.month + 1)
    return (date(ny, nm, d) - t).days


def treasury_summary(conn, *, today: date | None = None) -> dict[str, Any]:
    """Compute Tomey General Company holding-company cash flow AFTER all active seller-carry notes."""
    t = today or date.today()
    sub_sum = acq_store.subsidiary_summary(conn)
    notes = acq_store.list_seller_notes(conn)
    active_notes = [n for n in notes if n["status"] == "active"]

    total_monthly_notes = sum(int(n["monthly_payment"] or 0) for n in active_notes)
    total_note_balance = sum(int(n["current_balance"] or 0) for n in active_notes)
    true_free_cf = int(sub_sum["monthly_net"]) - total_monthly_notes
    reserves = int(sub_sum["cash_reserve"])
    reserve_months = round(reserves / total_monthly_notes, 1) if total_monthly_notes > 0 else (99.0 if reserves > 0 else 0.0)

    this_month_prefix = t.strftime("%Y-%m")
    upcoming_payments: list[dict[str, Any]] = []
    upcoming_balloons: list[dict[str, Any]] = []
    for n in active_notes:
        days_left = _days_until_due_day(int(n.get("due_day") or 1), today=t)
        already_paid_month = str(n.get("last_paid_at") or "").startswith(this_month_prefix)
        if days_left <= 7 and not already_paid_month:
            upcoming_payments.append({
                "note_id": n["id"],
                "deal_title": n["deal_title"],
                "lender_name": n["lender_name"],
                "monthly_payment": int(n["monthly_payment"]),
                "due_day": int(n["due_day"]),
                "days_left": days_left,
            })
        bdate_str = str(n.get("balloon_date") or "").strip()
        if bdate_str:
            try:
                bdate = date.fromisoformat(bdate_str[:10])
                bdays = (bdate - t).days
                if 0 <= bdays <= 180:
                    upcoming_balloons.append({
                        "note_id": n["id"],
                        "deal_title": n["deal_title"],
                        "balance": int(n["current_balance"]),
                        "balloon_date": bdate_str[:10],
                        "days_left": bdays,
                    })
            except ValueError:
                pass

    return {
        "subsidiaries_count": sub_sum["count"],
        "monthly_revenue": sub_sum["monthly_revenue"],
        "monthly_expenses": sub_sum["monthly_expenses"],
        "subsidiary_net_monthly": sub_sum["monthly_net"],
        "active_notes_count": len(active_notes),
        "monthly_notes_total": total_monthly_notes,
        "true_free_cash_flow": true_free_cf,
        "total_note_balance": total_note_balance,
        "cash_reserve": reserves,
        "note_reserve_months": reserve_months,
        "avg_autonomy": sub_sum["avg_autonomy"],
        "upcoming_payments": upcoming_payments,
        "upcoming_balloons": upcoming_balloons,
    }


def evaluate_guardrails(conn, *, today: date | None = None) -> list[dict[str, Any]]:
    """Management-by-exception absentee-owner watchdog. Returns ONLY actionable red-line alerts."""
    t = today or date.today()
    alerts: list[dict[str, Any]] = []
    subs = acq_store.list_subsidiaries(conn)
    notes = acq_store.list_seller_notes(conn)
    tsum = treasury_summary(conn, today=t)

    notes_by_sub: dict[int, int] = {}
    for n in notes:
        if n["status"] == "active" and n.get("subsidiary_id"):
            sid = int(n["subsidiary_id"])
            notes_by_sub[sid] = notes_by_sub.get(sid, 0) + int(n["monthly_payment"] or 0)

    for s in subs:
        if s["status"] not in ("active", "ramping"):
            continue
        sid = int(s["id"])
        name = s["name"]
        net = int(s["monthly_net"])
        exp = int(s["monthly_expenses"])
        rev = int(s["monthly_revenue"])
        res = int(s["cash_reserve"])
        margin = float(s["margin_pct"])
        auto = int(s["autonomy_score"])
        sub_note_pmt = notes_by_sub.get(sid, 0)

        # Red Line 1: Thin reserve relative to seller note (2x note) or monthly expenses (1x)
        if sub_note_pmt > 0 and res < (2 * sub_note_pmt):
            alerts.append({
                "code": f"sub_note_reserve:{sid}",
                "severity": "critical",
                "title": f"{name}: Cash reserve below 2x seller-note buffer",
                "detail": f"Reserve is ${res:,} vs. 2-month note buffer of ${2 * sub_note_pmt:,} (${sub_note_pmt:,}/mo note). Pause cash sweeps until reserve refills.",
            })
        elif exp > 0 and res < exp:
            alerts.append({
                "code": f"sub_exp_reserve:{sid}",
                "severity": "warning",
                "title": f"{name}: Cash reserve under 1 month of expenses",
                "detail": f"Cash reserve (${res:,}) is below 1 month of operating expenses (${exp:,}/mo).",
            })

        # Red Line 2: Negative profit or thin margin (<10%)
        if net < 0:
            alerts.append({
                "code": f"sub_negative:{sid}",
                "severity": "critical",
                "title": f"{name}: Running cash-flow negative (-${abs(net):,}/mo)",
                "detail": f"Revenue ${rev:,}/mo vs. Expenses ${exp:,}/mo. Audit pricing & overhead immediately.",
            })
        elif rev > 0 and margin < 10.0:
            alerts.append({
                "code": f"sub_low_margin:{sid}",
                "severity": "warning",
                "title": f"{name}: Thin net margin ({margin:.1f}%)",
                "detail": f"Net margin dropped under 10% (${net:,}/mo on ${rev:,}/mo revenue).",
            })

        # Red Line 3: Autonomy bottleneck (<= 4/10)
        if auto <= 4:
            alerts.append({
                "code": f"sub_autonomy:{sid}",
                "severity": "info",
                "title": f"{name}: Autonomy bottleneck ({auto}/10)",
                "detail": "Still heavily owner-dependent — document weekly SOPs and delegate operations to a lead manager.",
            })

    # Red Line 4: Upcoming seller-note payments due in <= 7 days
    for up in tsum["upcoming_payments"]:
        alerts.append({
            "code": f"note_due:{up['note_id']}:{t.strftime('%Y-%m')}",
            "severity": "critical" if up["days_left"] <= 2 else "warning",
            "title": f"Seller note due in {up['days_left']}d: {up['deal_title']} (${up['monthly_payment']:,})",
            "detail": f"Pay ${up['monthly_payment']:,} to {up['lender_name']} by day {up['due_day']} of the month to protect your seller-financing standing.",
        })

    # Red Line 5: Balloon maturity approaching within 180 days
    for bal in tsum["upcoming_balloons"]:
        alerts.append({
            "code": f"note_balloon:{bal['note_id']}",
            "severity": "critical",
            "title": f"Balloon payment approaching ({bal['days_left']}d): {bal['deal_title']}",
            "detail": f"${bal['balance']:,} balance matures on {bal['balloon_date']}. Start refinancing or seller-extension negotiation now.",
        })

    # Red Line 6: Holding-company negative free cash flow after all seller notes
    if tsum["active_notes_count"] > 0 and tsum["true_free_cash_flow"] < 0:
        alerts.append({
            "code": "holding_negative_fcf",
            "severity": "critical",
            "title": f"Holding Company Free Cash Flow Negative (-${abs(tsum['true_free_cash_flow']):,}/mo)",
            "detail": f"Combined subsidiary net (${tsum['subsidiary_net_monthly']:,}/mo) is less than total monthly seller notes (${tsum['monthly_notes_total']:,}/mo).",
        })

    return alerts
