"""SQLite persistence layer for the General Company Command Suite (all 6 modules)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import sqlite3
from typing import Any

from config import DB_PATH

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cmd_bids (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bid_key TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    agency TEXT DEFAULT '',
    jurisdiction TEXT DEFAULT 'Michigan',
    source TEXT DEFAULT '',
    url TEXT DEFAULT '',
    due_date TEXT DEFAULT '',
    estimated_value TEXT DEFAULT '',
    fit_score INTEGER DEFAULT 50,
    matched_keywords TEXT DEFAULT '',
    summary TEXT DEFAULT '',
    status TEXT DEFAULT 'new',
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cmd_distressed (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prop_key TEXT UNIQUE NOT NULL,
    address TEXT NOT NULL,
    county TEXT DEFAULT 'Manistee County',
    state TEXT DEFAULT 'MI',
    distress_type TEXT DEFAULT 'tax_delinquent',
    source TEXT DEFAULT '',
    url TEXT DEFAULT '',
    owner_name TEXT DEFAULT '',
    owner_contact TEXT DEFAULT '',
    assessed_value INTEGER DEFAULT 0,
    minimum_bid INTEGER DEFAULT 0,
    sale_date TEXT DEFAULT '',
    equity_score INTEGER DEFAULT 50,
    summary TEXT DEFAULT '',
    status TEXT DEFAULT 'new',
    pushed_acq_deal_id INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cmd_grants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grant_key TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    agency TEXT DEFAULT '',
    program_type TEXT DEFAULT 'grant',
    region TEXT DEFAULT 'Michigan / Rural',
    url TEXT DEFAULT '',
    amount_range TEXT DEFAULT '',
    deadline TEXT DEFAULT '',
    fit_score INTEGER DEFAULT 50,
    eligibility TEXT DEFAULT '',
    summary TEXT DEFAULT '',
    status TEXT DEFAULT 'new',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cmd_compliance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_key TEXT UNIQUE NOT NULL,
    entity_name TEXT NOT NULL,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    jurisdiction TEXT DEFAULT 'Michigan / Manistee County',
    due_date TEXT NOT NULL,
    recurrence TEXT DEFAULT 'annual',
    estimated_cost REAL DEFAULT 0.0,
    filing_url TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    status TEXT DEFAULT 'active',
    last_alert_window INTEGER DEFAULT 999,
    completed_at TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cmd_properties (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    address TEXT NOT NULL,
    county TEXT DEFAULT 'Manistee County',
    entity_name TEXT DEFAULT 'Tomey General Company LLC',
    management_mode TEXT DEFAULT 'west_shore_pm',
    pm_partner TEXT DEFAULT 'West Shore Property Management',
    pm_fee_pct REAL DEFAULT 10.0,
    monthly_debt_service REAL DEFAULT 0.0,
    monthly_tax_ins REAL DEFAULT 0.0,
    rental_code_notes TEXT DEFAULT '',
    status TEXT DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cmd_units (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    property_id INTEGER NOT NULL,
    unit_label TEXT NOT NULL,
    beds_baths TEXT DEFAULT '',
    monthly_rent REAL DEFAULT 0.0,
    deposit_held REAL DEFAULT 0.0,
    tenant_name TEXT DEFAULT '',
    tenant_email TEXT DEFAULT '',
    tenant_phone TEXT DEFAULT '',
    lease_start TEXT DEFAULT '',
    lease_end TEXT DEFAULT '',
    rent_due_day INTEGER DEFAULT 1,
    occupancy_status TEXT DEFAULT 'vacant',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cmd_rent_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    unit_id INTEGER NOT NULL,
    period_ym TEXT NOT NULL,
    amount_due REAL NOT NULL,
    amount_paid REAL DEFAULT 0.0,
    status TEXT DEFAULT 'due',
    paid_at TEXT DEFAULT '',
    reminder_sent_at TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(unit_id, period_ym)
);

CREATE TABLE IF NOT EXISTS cmd_maintenance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    property_id INTEGER NOT NULL,
    unit_id INTEGER DEFAULT 0,
    title TEXT NOT NULL,
    priority TEXT DEFAULT 'normal',
    assigned_to TEXT DEFAULT 'In-House / Local Vendor',
    estimated_cost REAL DEFAULT 0.0,
    status TEXT DEFAULT 'open',
    desk_work_order_ref TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cmd_surplus (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lot_key TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    platform TEXT DEFAULT '',
    location TEXT DEFAULT 'Michigan',
    url TEXT DEFAULT '',
    current_bid REAL DEFAULT 0.0,
    max_bid_cap REAL DEFAULT 0.0,
    closes_at TEXT DEFAULT '',
    category TEXT DEFAULT '',
    matched_keyword TEXT DEFAULT '',
    deal_score INTEGER DEFAULT 50,
    summary TEXT DEFAULT '',
    status TEXT DEFAULT 'watching',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cmd_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    found_count INTEGER DEFAULT 0,
    new_count INTEGER DEFAULT 0,
    outcome TEXT DEFAULT 'ok',
    detail TEXT DEFAULT '',
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.executescript(_SCHEMA)
    return conn


def record_run(
    conn: sqlite3.Connection,
    *,
    kind: str,
    found_count: int = 0,
    new_count: int = 0,
    outcome: str = "ok",
    detail: str = "",
    started_at: str = "",
) -> None:
    now = _now()
    conn.execute(
        """INSERT INTO cmd_runs (kind, found_count, new_count, outcome, detail, started_at, ended_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (kind, int(found_count), int(new_count), outcome, str(detail or "")[:400], started_at or now, now),
    )
    conn.commit()


def recent_runs(conn: sqlite3.Connection, *, limit: int = 20) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM cmd_runs ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    return [dict(r) for r in rows]


# --- 1. Public Bids & RFPs ---

def upsert_bid(conn: sqlite3.Connection, bid: dict[str, Any]) -> tuple[int, bool]:
    now = _now()
    key = str(bid["bid_key"]).strip()
    existing = conn.execute("SELECT id FROM cmd_bids WHERE bid_key = ?", (key,)).fetchone()
    if existing:
        conn.execute(
            """UPDATE cmd_bids
               SET title=?, agency=?, jurisdiction=?, source=?, url=?, due_date=?,
                   estimated_value=?, fit_score=?, matched_keywords=?, summary=?, updated_at=?
               WHERE id=?""",
            (
                str(bid.get("title") or "")[:240],
                str(bid.get("agency") or "")[:160],
                str(bid.get("jurisdiction") or "Michigan")[:120],
                str(bid.get("source") or "")[:80],
                str(bid.get("url") or "")[:400],
                str(bid.get("due_date") or "")[:40],
                str(bid.get("estimated_value") or "")[:60],
                int(bid.get("fit_score") or 50),
                str(bid.get("matched_keywords") or "")[:200],
                str(bid.get("summary") or "")[:500],
                now,
                int(existing["id"]),
            ),
        )
        conn.commit()
        return int(existing["id"]), False
    cur = conn.execute(
        """INSERT INTO cmd_bids
           (bid_key, title, agency, jurisdiction, source, url, due_date, estimated_value,
            fit_score, matched_keywords, summary, status, notes, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            key,
            str(bid.get("title") or "")[:240],
            str(bid.get("agency") or "")[:160],
            str(bid.get("jurisdiction") or "Michigan")[:120],
            str(bid.get("source") or "")[:80],
            str(bid.get("url") or "")[:400],
            str(bid.get("due_date") or "")[:40],
            str(bid.get("estimated_value") or "")[:60],
            int(bid.get("fit_score") or 50),
            str(bid.get("matched_keywords") or "")[:200],
            str(bid.get("summary") or "")[:500],
            str(bid.get("status") or "new"),
            str(bid.get("notes") or "")[:400],
            now,
            now,
        ),
    )
    conn.commit()
    return int(cur.lastrowid), True


def list_bids(conn: sqlite3.Connection, *, status: str = "", limit: int = 80) -> list[dict[str, Any]]:
    if status:
        rows = conn.execute(
            "SELECT * FROM cmd_bids WHERE status=? ORDER BY fit_score DESC, id DESC LIMIT ?",
            (status, int(limit)),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM cmd_bids ORDER BY CASE status WHEN 'pursuing' THEN 0 WHEN 'new' THEN 1 WHEN 'submitted' THEN 2 WHEN 'won' THEN 3 ELSE 4 END, fit_score DESC, id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [dict(r) for r in rows]


def get_bid(conn: sqlite3.Connection, bid_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM cmd_bids WHERE id=?", (int(bid_id),)).fetchone()
    return dict(row) if row else None


def set_bid_status(conn: sqlite3.Connection, bid_id: int, status: str) -> bool:
    if status not in ("new", "pursuing", "submitted", "won", "skipped"):
        return False
    cur = conn.execute("UPDATE cmd_bids SET status=?, updated_at=? WHERE id=?", (status, _now(), int(bid_id)))
    conn.commit()
    return cur.rowcount > 0


# --- 2. Off-Market Distressed Property Radar ---

def upsert_distressed(conn: sqlite3.Connection, prop: dict[str, Any]) -> tuple[int, bool]:
    now = _now()
    key = str(prop["prop_key"]).strip()
    existing = conn.execute("SELECT id FROM cmd_distressed WHERE prop_key=?", (key,)).fetchone()
    if existing:
        conn.execute(
            """UPDATE cmd_distressed
               SET address=?, county=?, state=?, distress_type=?, source=?, url=?,
                   owner_name=?, owner_contact=?, assessed_value=?, minimum_bid=?,
                   sale_date=?, equity_score=?, summary=?, updated_at=?
               WHERE id=?""",
            (
                str(prop.get("address") or "")[:240],
                str(prop.get("county") or "Manistee County")[:100],
                str(prop.get("state") or "MI")[:16],
                str(prop.get("distress_type") or "tax_delinquent")[:40],
                str(prop.get("source") or "")[:80],
                str(prop.get("url") or "")[:400],
                str(prop.get("owner_name") or "")[:120],
                str(prop.get("owner_contact") or "")[:160],
                int(prop.get("assessed_value") or 0),
                int(prop.get("minimum_bid") or 0),
                str(prop.get("sale_date") or "")[:40],
                int(prop.get("equity_score") or 50),
                str(prop.get("summary") or "")[:500],
                now,
                int(existing["id"]),
            ),
        )
        conn.commit()
        return int(existing["id"]), False
    cur = conn.execute(
        """INSERT INTO cmd_distressed
           (prop_key, address, county, state, distress_type, source, url, owner_name,
            owner_contact, assessed_value, minimum_bid, sale_date, equity_score, summary,
            status, pushed_acq_deal_id, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)""",
        (
            key,
            str(prop.get("address") or "")[:240],
            str(prop.get("county") or "Manistee County")[:100],
            str(prop.get("state") or "MI")[:16],
            str(prop.get("distress_type") or "tax_delinquent")[:40],
            str(prop.get("source") or "")[:80],
            str(prop.get("url") or "")[:400],
            str(prop.get("owner_name") or "")[:120],
            str(prop.get("owner_contact") or "")[:160],
            int(prop.get("assessed_value") or 0),
            int(prop.get("minimum_bid") or 0),
            str(prop.get("sale_date") or "")[:40],
            int(prop.get("equity_score") or 50),
            str(prop.get("summary") or "")[:500],
            str(prop.get("status") or "new"),
            now,
            now,
        ),
    )
    conn.commit()
    return int(cur.lastrowid), True


def list_distressed(conn: sqlite3.Connection, *, limit: int = 80) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM cmd_distressed ORDER BY CASE status WHEN 'pursuing' THEN 0 WHEN 'new' THEN 1 WHEN 'pushed' THEN 2 ELSE 3 END, equity_score DESC, id DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [dict(r) for r in rows]


def get_distressed(conn: sqlite3.Connection, prop_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM cmd_distressed WHERE id=?", (int(prop_id),)).fetchone()
    return dict(row) if row else None


def mark_distressed_pushed(conn: sqlite3.Connection, prop_id: int, acq_deal_id: int) -> None:
    conn.execute(
        "UPDATE cmd_distressed SET status='pushed', pushed_acq_deal_id=?, updated_at=? WHERE id=?",
        (int(acq_deal_id), _now(), int(prop_id)),
    )
    conn.commit()


def set_distressed_status(conn: sqlite3.Connection, prop_id: int, status: str) -> bool:
    if status not in ("new", "pursuing", "pushed", "skipped"):
        return False
    cur = conn.execute("UPDATE cmd_distressed SET status=?, updated_at=? WHERE id=?", (status, _now(), int(prop_id)))
    conn.commit()
    return cur.rowcount > 0


# --- 3. Rural & Rehab Grants / Cheap Capital ---

def upsert_grant(conn: sqlite3.Connection, g: dict[str, Any]) -> tuple[int, bool]:
    now = _now()
    key = str(g["grant_key"]).strip()
    existing = conn.execute("SELECT id FROM cmd_grants WHERE grant_key=?", (key,)).fetchone()
    if existing:
        conn.execute(
            """UPDATE cmd_grants
               SET title=?, agency=?, program_type=?, region=?, url=?, amount_range=?,
                   deadline=?, fit_score=?, eligibility=?, summary=?, updated_at=?
               WHERE id=?""",
            (
                str(g.get("title") or "")[:240],
                str(g.get("agency") or "")[:160],
                str(g.get("program_type") or "grant")[:40],
                str(g.get("region") or "Michigan / Rural")[:100],
                str(g.get("url") or "")[:400],
                str(g.get("amount_range") or "")[:80],
                str(g.get("deadline") or "")[:40],
                int(g.get("fit_score") or 50),
                str(g.get("eligibility") or "")[:240],
                str(g.get("summary") or "")[:500],
                now,
                int(existing["id"]),
            ),
        )
        conn.commit()
        return int(existing["id"]), False
    cur = conn.execute(
        """INSERT INTO cmd_grants
           (grant_key, title, agency, program_type, region, url, amount_range, deadline,
            fit_score, eligibility, summary, status, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            key,
            str(g.get("title") or "")[:240],
            str(g.get("agency") or "")[:160],
            str(g.get("program_type") or "grant")[:40],
            str(g.get("region") or "Michigan / Rural")[:100],
            str(g.get("url") or "")[:400],
            str(g.get("amount_range") or "")[:80],
            str(g.get("deadline") or "")[:40],
            int(g.get("fit_score") or 50),
            str(g.get("eligibility") or "")[:240],
            str(g.get("summary") or "")[:500],
            str(g.get("status") or "new"),
            now,
            now,
        ),
    )
    conn.commit()
    return int(cur.lastrowid), True


def list_grants(conn: sqlite3.Connection, *, limit: int = 80) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM cmd_grants ORDER BY CASE status WHEN 'applying' THEN 0 WHEN 'new' THEN 1 WHEN 'submitted' THEN 2 WHEN 'awarded' THEN 3 ELSE 4 END, fit_score DESC, id DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [dict(r) for r in rows]


def set_grant_status(conn: sqlite3.Connection, grant_id: int, status: str) -> bool:
    if status not in ("new", "applying", "submitted", "awarded", "skipped"):
        return False
    cur = conn.execute("UPDATE cmd_grants SET status=?, updated_at=? WHERE id=?", (status, _now(), int(grant_id)))
    conn.commit()
    return cur.rowcount > 0


# --- 4. Compliance & Rental Ordinance Tracker ---

def upsert_compliance(conn: sqlite3.Connection, item: dict[str, Any]) -> tuple[int, bool]:
    now = _now()
    key = str(item["item_key"]).strip()
    existing = conn.execute("SELECT id FROM cmd_compliance WHERE item_key=?", (key,)).fetchone()
    if existing:
        conn.execute(
            """UPDATE cmd_compliance
               SET entity_name=?, category=?, title=?, jurisdiction=?, due_date=?,
                   recurrence=?, estimated_cost=?, filing_url=?, notes=?, updated_at=?
               WHERE id=?""",
            (
                str(item.get("entity_name") or "Tomey General Company LLC")[:140],
                str(item.get("category") or "lara_llc")[:40],
                str(item.get("title") or "")[:200],
                str(item.get("jurisdiction") or "Michigan / Manistee County")[:120],
                str(item.get("due_date") or "")[:20],
                str(item.get("recurrence") or "annual")[:20],
                float(item.get("estimated_cost") or 0.0),
                str(item.get("filing_url") or "")[:300],
                str(item.get("notes") or "")[:400],
                now,
                int(existing["id"]),
            ),
        )
        conn.commit()
        return int(existing["id"]), False
    cur = conn.execute(
        """INSERT INTO cmd_compliance
           (item_key, entity_name, category, title, jurisdiction, due_date, recurrence,
            estimated_cost, filing_url, notes, status, last_alert_window, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', 999, ?, ?)""",
        (
            key,
            str(item.get("entity_name") or "Tomey General Company LLC")[:140],
            str(item.get("category") or "lara_llc")[:40],
            str(item.get("title") or "")[:200],
            str(item.get("jurisdiction") or "Michigan / Manistee County")[:120],
            str(item.get("due_date") or "")[:20],
            str(item.get("recurrence") or "annual")[:20],
            float(item.get("estimated_cost") or 0.0),
            str(item.get("filing_url") or "")[:300],
            str(item.get("notes") or "")[:400],
            now,
            now,
        ),
    )
    conn.commit()
    return int(cur.lastrowid), True


def list_compliance(conn: sqlite3.Connection, *, include_done: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM cmd_compliance"
    if not include_done:
        sql += " WHERE status != 'done'"
    sql += " ORDER BY due_date ASC, id ASC"
    today = date.today()
    out: list[dict[str, Any]] = []
    for r in conn.execute(sql).fetchall():
        d = dict(r)
        try:
            due = date.fromisoformat(str(d["due_date"])[:10])
            d["days_left"] = (due - today).days
        except ValueError:
            d["days_left"] = 999
        out.append(d)
    return out


def complete_compliance(conn: sqlite3.Connection, item_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM cmd_compliance WHERE id=?", (int(item_id),)).fetchone()
    if not row:
        return None
    d = dict(row)
    now = _now()
    rec = str(d.get("recurrence") or "once").lower()
    if rec in ("annual", "quarterly", "monthly"):
        try:
            old_due = date.fromisoformat(str(d["due_date"])[:10])
        except ValueError:
            old_due = date.today()
        if rec == "annual":
            next_due = date(old_due.year + 1, old_due.month, min(old_due.day, 28))
        elif rec == "quarterly":
            next_due = old_due + timedelta(days=91)
        else:
            next_due = old_due + timedelta(days=30)
        conn.execute(
            "UPDATE cmd_compliance SET due_date=?, last_alert_window=999, completed_at=?, updated_at=? WHERE id=?",
            (next_due.isoformat(), now, now, int(item_id)),
        )
    else:
        conn.execute(
            "UPDATE cmd_compliance SET status='done', completed_at=?, updated_at=? WHERE id=?",
            (now, now, int(item_id)),
        )
    conn.commit()
    return dict(conn.execute("SELECT * FROM cmd_compliance WHERE id=?", (int(item_id),)).fetchone())


def delete_compliance(conn: sqlite3.Connection, item_id: int) -> bool:
    cur = conn.execute("DELETE FROM cmd_compliance WHERE id=?", (int(item_id),))
    conn.commit()
    return cur.rowcount > 0


# --- 5. In-House Property & Tenant Operations ---

def add_property(conn: sqlite3.Connection, data: dict[str, Any]) -> int:
    now = _now()
    cur = conn.execute(
        """INSERT INTO cmd_properties
           (name, address, county, entity_name, management_mode, pm_partner, pm_fee_pct,
            monthly_debt_service, monthly_tax_ins, rental_code_notes, status, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)""",
        (
            str(data.get("name") or "Rental Property")[:140],
            str(data.get("address") or "")[:220],
            str(data.get("county") or "Manistee County")[:80],
            str(data.get("entity_name") or "Tomey General Company LLC")[:140],
            str(data.get("management_mode") or "west_shore_pm")[:30],
            str(data.get("pm_partner") or "West Shore Property Management")[:120],
            float(data.get("pm_fee_pct") or 10.0),
            float(data.get("monthly_debt_service") or 0.0),
            float(data.get("monthly_tax_ins") or 0.0),
            str(data.get("rental_code_notes") or "")[:300],
            now,
            now,
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def toggle_property_management_mode(conn: sqlite3.Connection, prop_id: int, mode: str) -> bool:
    if mode not in ("west_shore_pm", "in_house"):
        return False
    cur = conn.execute(
        "UPDATE cmd_properties SET management_mode=?, updated_at=? WHERE id=?",
        (mode, _now(), int(prop_id)),
    )
    conn.commit()
    return cur.rowcount > 0


def add_unit(conn: sqlite3.Connection, data: dict[str, Any]) -> int:
    now = _now()
    occ = "occupied" if str(data.get("tenant_name") or "").strip() else str(data.get("occupancy_status") or "vacant")
    cur = conn.execute(
        """INSERT INTO cmd_units
           (property_id, unit_label, beds_baths, monthly_rent, deposit_held, tenant_name,
            tenant_email, tenant_phone, lease_start, lease_end, rent_due_day, occupancy_status,
            created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            int(data["property_id"]),
            str(data.get("unit_label") or "Unit A")[:60],
            str(data.get("beds_baths") or "")[:40],
            float(data.get("monthly_rent") or 0.0),
            float(data.get("deposit_held") or 0.0),
            str(data.get("tenant_name") or "")[:120],
            str(data.get("tenant_email") or "")[:160],
            str(data.get("tenant_phone") or "")[:40],
            str(data.get("lease_start") or "")[:20],
            str(data.get("lease_end") or "")[:20],
            max(1, min(28, int(data.get("rent_due_day") or 1))),
            occ,
            now,
            now,
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def ensure_monthly_rent_ledger(conn: sqlite3.Connection, period_ym: str | None = None) -> int:
    ym = period_ym or date.today().strftime("%Y-%m")
    now = _now()
    units = conn.execute(
        "SELECT id, monthly_rent FROM cmd_units WHERE occupancy_status='occupied' AND monthly_rent > 0"
    ).fetchall()
    created = 0
    for u in units:
        cur = conn.execute(
            """INSERT OR IGNORE INTO cmd_rent_ledger (unit_id, period_ym, amount_due, amount_paid, status, created_at)
               VALUES (?, ?, ?, 0.0, 'due', ?)""",
            (int(u["id"]), ym, float(u["monthly_rent"]), now),
        )
        created += int(cur.rowcount > 0)
    conn.commit()
    return created


def mark_rent_paid(conn: sqlite3.Connection, ledger_id: int, amount_paid: float | None = None) -> bool:
    row = conn.execute("SELECT * FROM cmd_rent_ledger WHERE id=?", (int(ledger_id),)).fetchone()
    if not row:
        return False
    amt = float(row["amount_due"]) if amount_paid is None else float(amount_paid)
    st = "paid" if amt >= float(row["amount_due"]) - 0.01 else "partial"
    conn.execute(
        "UPDATE cmd_rent_ledger SET amount_paid=?, status=?, paid_at=? WHERE id=?",
        (amt, st, _now(), int(ledger_id)),
    )
    conn.commit()
    return True


def add_maintenance_ticket(conn: sqlite3.Connection, data: dict[str, Any]) -> int:
    now = _now()
    cur = conn.execute(
        """INSERT INTO cmd_maintenance
           (property_id, unit_id, title, priority, assigned_to, estimated_cost, status, desk_work_order_ref, notes, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)""",
        (
            int(data["property_id"]),
            int(data.get("unit_id") or 0),
            str(data.get("title") or "Maintenance issue")[:200],
            str(data.get("priority") or "normal")[:20],
            str(data.get("assigned_to") or "In-House / Local Vendor")[:120],
            float(data.get("estimated_cost") or 0.0),
            str(data.get("desk_work_order_ref") or "")[:80],
            str(data.get("notes") or "")[:400],
            now,
            now,
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def set_maintenance_status(conn: sqlite3.Connection, ticket_id: int, status: str) -> bool:
    if status not in ("open", "in_progress", "done"):
        return False
    cur = conn.execute("UPDATE cmd_maintenance SET status=?, updated_at=? WHERE id=?", (status, _now(), int(ticket_id)))
    conn.commit()
    return cur.rowcount > 0


def rental_portfolio_summary(conn: sqlite3.Connection, period_ym: str | None = None) -> dict[str, Any]:
    ym = period_ym or date.today().strftime("%Y-%m")
    ensure_monthly_rent_ledger(conn, ym)
    props = [dict(r) for r in conn.execute("SELECT * FROM cmd_properties ORDER BY id DESC").fetchall()]
    units = [dict(r) for r in conn.execute("SELECT * FROM cmd_units ORDER BY property_id, unit_label").fetchall()]
    ledger = [
        dict(r)
        for r in conn.execute(
            """SELECT l.*, u.unit_label, u.tenant_name, u.tenant_email, u.property_id, p.name AS property_name
               FROM cmd_rent_ledger l
               JOIN cmd_units u ON u.id = l.unit_id
               JOIN cmd_properties p ON p.id = u.property_id
               WHERE l.period_ym = ?
               ORDER BY l.status ASC, p.name ASC, u.unit_label ASC""",
            (ym,),
        ).fetchall()
    ]
    tickets = [
        dict(r)
        for r in conn.execute(
            """SELECT m.*, p.name AS property_name
               FROM cmd_maintenance m
               JOIN cmd_properties p ON p.id = m.property_id
               ORDER BY CASE m.status WHEN 'open' THEN 0 WHEN 'in_progress' THEN 1 ELSE 2 END, m.id DESC
               LIMIT 40"""
        ).fetchall()
    ]

    units_by_prop: dict[int, list[dict[str, Any]]] = {}
    for u in units:
        units_by_prop.setdefault(int(u["property_id"]), []).append(u)

    total_rent_potential = 0.0
    total_rent_occupied = 0.0
    total_pm_fees = 0.0
    total_debt_tax = 0.0
    for p in props:
        pu = units_by_prop.get(int(p["id"]), [])
        p["units"] = pu
        p_gross = sum(float(u["monthly_rent"] or 0.0) for u in pu if u["occupancy_status"] == "occupied")
        p_pot = sum(float(u["monthly_rent"] or 0.0) for u in pu)
        pm_fee = p_gross * (float(p["pm_fee_pct"] or 10.0) / 100.0) if p["management_mode"] == "west_shore_pm" else 0.0
        fixed = float(p["monthly_debt_service"] or 0.0) + float(p["monthly_tax_ins"] or 0.0)
        p["occupied_rent"] = round(p_gross, 2)
        p["potential_rent"] = round(p_pot, 2)
        p["monthly_pm_fee"] = round(pm_fee, 2)
        p["monthly_net"] = round(p_gross - pm_fee - fixed, 2)
        total_rent_potential += p_pot
        total_rent_occupied += p_gross
        total_pm_fees += pm_fee
        total_debt_tax += fixed

    collected = sum(float(l["amount_paid"] or 0.0) for l in ledger)
    billed = sum(float(l["amount_due"] or 0.0) for l in ledger)
    open_tickets = sum(1 for t in tickets if t["status"] != "done")
    return {
        "period_ym": ym,
        "properties": props,
        "units": units,
        "ledger": ledger,
        "tickets": tickets,
        "total_properties": len(props),
        "total_units": len(units),
        "occupied_units": sum(1 for u in units if u["occupancy_status"] == "occupied"),
        "monthly_gross_occupied": round(total_rent_occupied, 2),
        "monthly_potential_rent": round(total_rent_potential, 2),
        "monthly_pm_fees": round(total_pm_fees, 2),
        "monthly_net_cashflow": round(total_rent_occupied - total_pm_fees - total_debt_tax, 2),
        "rent_billed": round(billed, 2),
        "rent_collected": round(collected, 2),
        "open_tickets": open_tickets,
    }


# --- 6. Government & Municipal Surplus Auction Watcher ---

def upsert_surplus(conn: sqlite3.Connection, lot: dict[str, Any]) -> tuple[int, bool]:
    now = _now()
    key = str(lot["lot_key"]).strip()
    existing = conn.execute("SELECT id FROM cmd_surplus WHERE lot_key=?", (key,)).fetchone()
    if existing:
        conn.execute(
            """UPDATE cmd_surplus
               SET title=?, platform=?, location=?, url=?, current_bid=?, max_bid_cap=?,
                   closes_at=?, category=?, matched_keyword=?, deal_score=?, summary=?, updated_at=?
               WHERE id=?""",
            (
                str(lot.get("title") or "")[:240],
                str(lot.get("platform") or "")[:80],
                str(lot.get("location") or "Michigan")[:120],
                str(lot.get("url") or "")[:400],
                float(lot.get("current_bid") or 0.0),
                float(lot.get("max_bid_cap") or 0.0),
                str(lot.get("closes_at") or "")[:40],
                str(lot.get("category") or "")[:60],
                str(lot.get("matched_keyword") or "")[:80],
                int(lot.get("deal_score") or 50),
                str(lot.get("summary") or "")[:500],
                now,
                int(existing["id"]),
            ),
        )
        conn.commit()
        return int(existing["id"]), False
    cur = conn.execute(
        """INSERT INTO cmd_surplus
           (lot_key, title, platform, location, url, current_bid, max_bid_cap, closes_at,
            category, matched_keyword, deal_score, summary, status, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'watching', ?, ?)""",
        (
            key,
            str(lot.get("title") or "")[:240],
            str(lot.get("platform") or "")[:80],
            str(lot.get("location") or "Michigan")[:120],
            str(lot.get("url") or "")[:400],
            float(lot.get("current_bid") or 0.0),
            float(lot.get("max_bid_cap") or 0.0),
            str(lot.get("closes_at") or "")[:40],
            str(lot.get("category") or "")[:60],
            str(lot.get("matched_keyword") or "")[:80],
            int(lot.get("deal_score") or 50),
            str(lot.get("summary") or "")[:500],
            now,
            now,
        ),
    )
    conn.commit()
    return int(cur.lastrowid), True


def list_surplus(conn: sqlite3.Connection, *, limit: int = 80) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM cmd_surplus ORDER BY CASE status WHEN 'bidding' THEN 0 WHEN 'watching' THEN 1 WHEN 'won' THEN 2 ELSE 3 END, deal_score DESC, id DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [dict(r) for r in rows]


def set_surplus_status(conn: sqlite3.Connection, lot_id: int, status: str, max_bid_cap: float | None = None) -> bool:
    if status not in ("watching", "bidding", "won", "passed"):
        return False
    if max_bid_cap is not None:
        cur = conn.execute(
            "UPDATE cmd_surplus SET status=?, max_bid_cap=?, updated_at=? WHERE id=?",
            (status, float(max_bid_cap), _now(), int(lot_id)),
        )
    else:
        cur = conn.execute(
            "UPDATE cmd_surplus SET status=?, updated_at=? WHERE id=?",
            (status, _now(), int(lot_id)),
        )
    conn.commit()
    return cur.rowcount > 0


def overview_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    bids_open = int(conn.execute("SELECT COUNT(*) FROM cmd_bids WHERE status IN ('new','pursuing')").fetchone()[0])
    dist_open = int(conn.execute("SELECT COUNT(*) FROM cmd_distressed WHERE status IN ('new','pursuing')").fetchone()[0])
    grants_open = int(conn.execute("SELECT COUNT(*) FROM cmd_grants WHERE status IN ('new','applying')").fetchone()[0])
    surplus_open = int(conn.execute("SELECT COUNT(*) FROM cmd_surplus WHERE status IN ('watching','bidding')").fetchone()[0])
    comp = list_compliance(conn, include_done=False)
    due_soon = sum(1 for c in comp if c["days_left"] <= 30)
    overdue = sum(1 for c in comp if c["days_left"] < 0)
    rentals = rental_portfolio_summary(conn)
    return {
        "bids_open": bids_open,
        "distressed_open": dist_open,
        "grants_open": grants_open,
        "surplus_open": surplus_open,
        "compliance_active": len(comp),
        "compliance_due_30d": due_soon,
        "compliance_overdue": overdue,
        "properties": rentals["total_properties"],
        "units": rentals["total_units"],
        "occupied_units": rentals["occupied_units"],
        "rental_net_monthly": rentals["monthly_net_cashflow"],
        "open_tickets": rentals["open_tickets"],
    }
