"""SQLite persistence for seller-financing acquisition deals, underwriting, multi-channel outreach, and subsidiaries."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import sqlite3
from typing import Any

from acquisitions import underwriter
from storage import store as base_store

DDL = """
CREATE TABLE IF NOT EXISTS acquisition_deals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deal_key TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    asset_type TEXT NOT NULL DEFAULT 'business',
    platform TEXT NOT NULL DEFAULT '',
    listing_url TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    asking_price TEXT NOT NULL DEFAULT '',
    asking_price_num INTEGER,
    cash_flow TEXT NOT NULL DEFAULT '',
    cash_flow_num INTEGER,
    monthly_payment INTEGER NOT NULL DEFAULT 0,
    monthly_net INTEGER NOT NULL DEFAULT 0,
    dscr REAL NOT NULL DEFAULT 0.0,
    underwrite_verdict TEXT NOT NULL DEFAULT 'NEEDS_FINANCIALS',
    terms_note TEXT NOT NULL DEFAULT '',
    financing_score INTEGER NOT NULL DEFAULT 0,
    financing_signals TEXT NOT NULL DEFAULT '',
    zero_down INTEGER NOT NULL DEFAULT 0,
    priority_tier TEXT NOT NULL DEFAULT 'standard',
    broker_name TEXT NOT NULL DEFAULT '',
    broker_email TEXT NOT NULL DEFAULT '',
    email_status TEXT NOT NULL DEFAULT 'unknown',
    broker_phone TEXT NOT NULL DEFAULT '',
    contact_form_url TEXT NOT NULL DEFAULT '',
    excerpt TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT 'queued',
    step_sent INTEGER NOT NULL DEFAULT 0,
    last_sent_at TEXT NOT NULL DEFAULT '',
    next_send_at TEXT NOT NULL DEFAULT '',
    last_message_id TEXT NOT NULL DEFAULT '',
    sms_sent_at TEXT NOT NULL DEFAULT '',
    form_submitted_at TEXT NOT NULL DEFAULT '',
    auto_replied_at TEXT NOT NULL DEFAULT '',
    reply_classification TEXT NOT NULL DEFAULT '',
    reply_snippet TEXT NOT NULL DEFAULT '',
    replied_at TEXT NOT NULL DEFAULT '',
    alerted_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    discovered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS acquisition_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deal_id INTEGER NOT NULL,
    direction TEXT NOT NULL,
    step INTEGER NOT NULL DEFAULT 0,
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    message_id TEXT NOT NULL DEFAULT '',
    classification TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY(deal_id) REFERENCES acquisition_deals(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS acquisition_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    query TEXT NOT NULL DEFAULT '',
    found_count INTEGER NOT NULL DEFAULT 0,
    new_count INTEGER NOT NULL DEFAULT 0,
    sent_count INTEGER NOT NULL DEFAULT 0,
    replies_count INTEGER NOT NULL DEFAULT 0,
    alerts_count INTEGER NOT NULL DEFAULT 0,
    outcome TEXT NOT NULL DEFAULT 'ok',
    detail TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS acquisition_subsidiaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    industry TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    monthly_revenue INTEGER NOT NULL DEFAULT 0,
    monthly_expenses INTEGER NOT NULL DEFAULT 0,
    cash_reserve INTEGER NOT NULL DEFAULT 0,
    manager_name TEXT NOT NULL DEFAULT '',
    autonomy_score INTEGER NOT NULL DEFAULT 5,
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);


CREATE TABLE IF NOT EXISTS acquisition_diligence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deal_id INTEGER NOT NULL,
    item_key TEXT NOT NULL,
    label TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(deal_id, item_key),
    FOREIGN KEY(deal_id) REFERENCES acquisition_deals(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS acquisition_audits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deal_id INTEGER NOT NULL,
    verdict TEXT NOT NULL,
    risk_score INTEGER NOT NULL DEFAULT 0,
    red_flags_json TEXT NOT NULL DEFAULT '[]',
    positives_json TEXT NOT NULL DEFAULT '[]',
    source_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY(deal_id) REFERENCES acquisition_deals(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS acquisition_seller_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subsidiary_id INTEGER,
    lender_name TEXT NOT NULL,
    deal_title TEXT NOT NULL,
    original_principal INTEGER NOT NULL DEFAULT 0,
    current_balance INTEGER NOT NULL DEFAULT 0,
    interest_rate_pct REAL NOT NULL DEFAULT 7.0,
    monthly_payment INTEGER NOT NULL DEFAULT 0,
    due_day INTEGER NOT NULL DEFAULT 1,
    balloon_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    last_paid_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_acq_deals_stage ON acquisition_deals(stage);
CREATE INDEX IF NOT EXISTS idx_acq_deals_email ON acquisition_deals(broker_email);
CREATE INDEX IF NOT EXISTS idx_acq_deals_msgid ON acquisition_deals(last_message_id);
"""

_MIGRATION_COLS: tuple[tuple[str, str], ...] = (
    ("zero_down", "INTEGER NOT NULL DEFAULT 0"),
    ("priority_tier", "TEXT NOT NULL DEFAULT 'standard'"),
    ("cash_flow_num", "INTEGER"),
    ("monthly_payment", "INTEGER NOT NULL DEFAULT 0"),
    ("monthly_net", "INTEGER NOT NULL DEFAULT 0"),
    ("dscr", "REAL NOT NULL DEFAULT 0.0"),
    ("underwrite_verdict", "TEXT NOT NULL DEFAULT 'NEEDS_FINANCIALS'"),
    ("contact_form_url", "TEXT NOT NULL DEFAULT ''"),
    ("sms_sent_at", "TEXT NOT NULL DEFAULT ''"),
    ("form_submitted_at", "TEXT NOT NULL DEFAULT ''"),
    ("auto_replied_at", "TEXT NOT NULL DEFAULT ''"),
)


def connect() -> sqlite3.Connection:
    conn = base_store.connect()
    conn.row_factory = sqlite3.Row
    ensure_tables(conn)
    return conn


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(DDL)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(acquisition_deals)").fetchall()}
    for col_name, col_def in _MIGRATION_COLS:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE acquisition_deals ADD COLUMN {col_name} {col_def}")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def upsert_deal(conn: sqlite3.Connection, deal: dict[str, Any], *, now: str | None = None) -> tuple[int, bool]:
    ensure_tables(conn)
    ts = now or _now()
    key = str(deal.get("deal_key") or "").strip()
    if not key:
        raise ValueError("deal_key is required")

    uw = underwriter.underwrite_deal(deal)
    existing = conn.execute(
        "SELECT id, broker_email, email_status, broker_phone, contact_form_url, stage FROM acquisition_deals WHERE deal_key = ?",
        (key,),
    ).fetchone()
    if existing:
        did = int(existing["id"])
        new_email = str(deal.get("broker_email") or "").strip() or existing["broker_email"]
        new_status = str(deal.get("email_status") or "").strip() if deal.get("broker_email") else existing["email_status"]
        new_phone = str(deal.get("broker_phone") or "").strip() or existing["broker_phone"]
        new_form = str(deal.get("contact_form_url") or "").strip() or existing["contact_form_url"]
        conn.execute(
            """UPDATE acquisition_deals
               SET title = COALESCE(NULLIF(?, ''), title),
                   asking_price = COALESCE(NULLIF(?, ''), asking_price),
                   asking_price_num = COALESCE(?, asking_price_num),
                   cash_flow = COALESCE(NULLIF(?, ''), cash_flow),
                   cash_flow_num = COALESCE(?, cash_flow_num),
                   monthly_payment = CASE WHEN ? > 0 THEN ? ELSE monthly_payment END,
                   monthly_net = CASE WHEN ? IS NOT NULL THEN ? ELSE monthly_net END,
                   dscr = CASE WHEN ? > 0 THEN ? ELSE dscr END,
                   underwrite_verdict = CASE WHEN ? != 'NEEDS_FINANCIALS' THEN ? ELSE underwrite_verdict END,
                   terms_note = COALESCE(NULLIF(?, ''), terms_note),
                   financing_score = MAX(financing_score, ?),
                   financing_signals = COALESCE(NULLIF(?, ''), financing_signals),
                   zero_down = MAX(zero_down, ?),
                   priority_tier = CASE
                       WHEN zero_down = 1 OR ? = 1 THEN 'zero_down'
                       WHEN ? = 'seller_financing' OR priority_tier = 'seller_financing' THEN 'seller_financing'
                       ELSE priority_tier
                   END,
                   broker_name = COALESCE(NULLIF(?, ''), broker_name),
                   broker_email = ?,
                   email_status = ?,
                   broker_phone = ?,
                   contact_form_url = ?,
                   excerpt = COALESCE(NULLIF(?, ''), excerpt),
                   updated_at = ?
               WHERE id = ?""",
            (
                str(deal.get("title") or "").strip(),
                str(deal.get("asking_price") or "").strip(),
                uw["asking_price_num"],
                str(deal.get("cash_flow") or "").strip(),
                uw["cash_flow_num"],
                uw["monthly_payment"],
                uw["monthly_payment"],
                uw["cash_flow_num"],
                uw["monthly_net"],
                uw["dscr"],
                uw["dscr"],
                uw["verdict"],
                uw["verdict"],
                str(deal.get("terms_note") or "").strip(),
                int(deal.get("financing_score") or 0),
                str(deal.get("financing_signals") or "").strip(),
                1 if deal.get("zero_down") else 0,
                1 if deal.get("zero_down") else 0,
                str(deal.get("priority_tier") or "standard").strip(),
                str(deal.get("broker_name") or "").strip(),
                new_email,
                new_status or "unknown",
                new_phone,
                new_form[:600],
                str(deal.get("excerpt") or "").strip()[:1200],
                ts,
                did,
            ),
        )
        conn.commit()
        return did, False

    cur = conn.execute(
        """INSERT INTO acquisition_deals (
               deal_key, title, asset_type, platform, listing_url, location,
               asking_price, asking_price_num, cash_flow, cash_flow_num,
               monthly_payment, monthly_net, dscr, underwrite_verdict,
               terms_note, financing_score, financing_signals, zero_down, priority_tier,
               broker_name, broker_email, email_status, broker_phone, contact_form_url,
               excerpt, stage, discovered_at, updated_at
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            key,
            str(deal.get("title") or "Untitled Opportunity").strip()[:220],
            str(deal.get("asset_type") or "business").strip(),
            str(deal.get("platform") or "").strip()[:120],
            str(deal.get("listing_url") or "").strip()[:600],
            str(deal.get("location") or "").strip()[:160],
            str(deal.get("asking_price") or "").strip()[:80],
            uw["asking_price_num"],
            str(deal.get("cash_flow") or "").strip()[:80],
            uw["cash_flow_num"],
            uw["monthly_payment"],
            uw["monthly_net"],
            uw["dscr"],
            uw["verdict"],
            str(deal.get("terms_note") or "").strip()[:240],
            int(deal.get("financing_score") or 0),
            str(deal.get("financing_signals") or "").strip()[:300],
            1 if deal.get("zero_down") else 0,
            str(deal.get("priority_tier") or ("zero_down" if deal.get("zero_down") else "standard")).strip()[:32],
            str(deal.get("broker_name") or "").strip()[:120],
            str(deal.get("broker_email") or "").strip()[:200],
            str(deal.get("email_status") or "unknown").strip(),
            str(deal.get("broker_phone") or "").strip()[:60],
            str(deal.get("contact_form_url") or "").strip()[:600],
            str(deal.get("excerpt") or "").strip()[:1200],
            str(deal.get("stage") or "queued").strip(),
            ts,
            ts,
        ),
    )
    conn.commit()
    return int(cur.lastrowid), True


def reunderwrite_all(conn: sqlite3.Connection) -> int:
    """Recompute zero-down DSCR & monthly net cash flow across all stored deals."""
    ensure_tables(conn)
    rows = conn.execute("SELECT * FROM acquisition_deals").fetchall()
    updated = 0
    for r in rows:
        d = dict(r)
        uw = underwriter.underwrite_deal(d)
        conn.execute(
            """UPDATE acquisition_deals
               SET asking_price_num = ?, cash_flow_num = ?, monthly_payment = ?,
                   monthly_net = ?, dscr = ?, underwrite_verdict = ?
               WHERE id = ?""",
            (
                uw["asking_price_num"],
                uw["cash_flow_num"],
                uw["monthly_payment"],
                uw["monthly_net"],
                uw["dscr"],
                uw["verdict"],
                int(d["id"]),
            ),
        )
        updated += 1
    conn.commit()
    return updated


def list_deals(
    conn: sqlite3.Connection,
    *,
    stage: str = "",
    zero_down_only: bool = False,
    cash_flow_positive_only: bool = False,
    limit: int = 200,
) -> list[dict[str, Any]]:
    ensure_tables(conn)
    sql = "SELECT * FROM acquisition_deals"
    clauses: list[str] = []
    params: list[Any] = []
    if stage and stage != "all":
        clauses.append("stage = ?")
        params.append(stage)
    if zero_down_only:
        clauses.append("zero_down = 1")
    if cash_flow_positive_only:
        clauses.append("underwrite_verdict = 'CASH_FLOW_POSITIVE'")
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += (
        " ORDER BY CASE stage WHEN 'interested' THEN 0 WHEN 'info_requested' THEN 1 "
        "WHEN 'under_contract' THEN 2 WHEN 'pursuing' THEN 3 WHEN 'queued' THEN 4 ELSE 5 END, "
        "zero_down DESC, CASE underwrite_verdict WHEN 'CASH_FLOW_POSITIVE' THEN 0 WHEN 'MARGINAL' THEN 1 "
        "WHEN 'NEEDS_FINANCIALS' THEN 2 ELSE 3 END, financing_score DESC, updated_at DESC LIMIT ?"
    )
    params.append(max(1, int(limit)))
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def get_deal(conn: sqlite3.Connection, deal_id: int) -> dict[str, Any] | None:
    ensure_tables(conn)
    row = conn.execute("SELECT * FROM acquisition_deals WHERE id = ?", (int(deal_id),)).fetchone()
    return dict(row) if row else None


def update_deal_stage(conn: sqlite3.Connection, deal_id: int, stage: str, *, notes: str | None = None) -> None:
    ensure_tables(conn)
    ts = _now()
    if notes is not None:
        conn.execute(
            "UPDATE acquisition_deals SET stage = ?, notes = ?, updated_at = ? WHERE id = ?",
            (stage, notes[:1000], ts, int(deal_id)),
        )
    else:
        conn.execute(
            "UPDATE acquisition_deals SET stage = ?, updated_at = ? WHERE id = ?",
            (stage, ts, int(deal_id)),
        )
    conn.commit()


def deals_due_for_pursuit(
    conn: sqlite3.Connection,
    *,
    now: str | None = None,
    limit: int = 10,
    max_steps: int = 3,
    zero_down_only: bool = False,
    skip_overpriced: bool = False,
) -> list[dict[str, Any]]:
    ensure_tables(conn)
    ts = now or _now()
    extra = ""
    if zero_down_only:
        extra += " AND zero_down = 1"
    if skip_overpriced:
        extra += " AND underwrite_verdict != 'OVERPRICED'"
    rows = conn.execute(
        f"""SELECT * FROM acquisition_deals
            WHERE stage IN ('queued', 'pursuing')
              AND broker_email != ''
              AND email_status IN ('valid', 'manual', 'unknown')
              AND step_sent < ?
              AND (next_send_at = '' OR next_send_at <= ?){extra}
            ORDER BY zero_down DESC,
                     CASE underwrite_verdict WHEN 'CASH_FLOW_POSITIVE' THEN 0 WHEN 'MARGINAL' THEN 1 WHEN 'NEEDS_FINANCIALS' THEN 2 ELSE 3 END,
                     financing_score DESC, step_sent ASC, id ASC
            LIMIT ?""",
        (int(max_steps), ts, max(1, int(limit))),
    ).fetchall()
    return [dict(r) for r in rows]


def deals_due_for_sms(
    conn: sqlite3.Connection,
    *,
    limit: int = 10,
    zero_down_only: bool = False,
    skip_overpriced: bool = False,
) -> list[dict[str, Any]]:
    ensure_tables(conn)
    extra = ""
    if zero_down_only:
        extra += " AND zero_down = 1"
    if skip_overpriced:
        extra += " AND underwrite_verdict != 'OVERPRICED'"
    rows = conn.execute(
        f"""SELECT * FROM acquisition_deals
            WHERE stage IN ('queued', 'pursuing')
              AND broker_phone != ''
              AND sms_sent_at = ''{extra}
            ORDER BY zero_down DESC, financing_score DESC, id ASC
            LIMIT ?""",
        (max(1, int(limit)),),
    ).fetchall()
    return [dict(r) for r in rows]


def deals_due_for_form_submit(
    conn: sqlite3.Connection,
    *,
    limit: int = 5,
    zero_down_only: bool = False,
    skip_overpriced: bool = False,
) -> list[dict[str, Any]]:
    ensure_tables(conn)
    extra = ""
    if zero_down_only:
        extra += " AND zero_down = 1"
    if skip_overpriced:
        extra += " AND underwrite_verdict != 'OVERPRICED'"
    rows = conn.execute(
        f"""SELECT * FROM acquisition_deals
            WHERE stage = 'queued'
              AND broker_email = ''
              AND contact_form_url != ''
              AND form_submitted_at = ''{extra}
            ORDER BY zero_down DESC, financing_score DESC, id ASC
            LIMIT ?""",
        (max(1, int(limit)),),
    ).fetchall()
    return [dict(r) for r in rows]


def record_outbound(
    conn: sqlite3.Connection,
    deal_id: int,
    *,
    step: int,
    subject: str,
    body: str,
    message_id: str,
    followup_days: int = 3,
    now: str | None = None,
) -> None:
    ensure_tables(conn)
    ts = now or _now()
    next_dt = (datetime.fromisoformat(ts) + timedelta(days=max(1, int(followup_days)))).isoformat(timespec="seconds")
    conn.execute(
        """INSERT INTO acquisition_messages (deal_id, direction, step, subject, body, message_id, created_at)
           VALUES (?, 'outbound', ?, ?, ?, ?, ?)""",
        (int(deal_id), int(step), subject, body, message_id, ts),
    )
    conn.execute(
        """UPDATE acquisition_deals
           SET stage = 'pursuing',
               step_sent = ?,
               last_sent_at = ?,
               next_send_at = ?,
               last_message_id = ?,
               updated_at = ?
           WHERE id = ?""",
        (int(step), ts, next_dt, message_id, ts, int(deal_id)),
    )
    conn.commit()


def record_sms_sent(conn: sqlite3.Connection, deal_id: int, body: str, sid: str = "", now: str | None = None) -> None:
    ensure_tables(conn)
    ts = now or _now()
    conn.execute(
        """INSERT INTO acquisition_messages (deal_id, direction, step, subject, body, message_id, created_at)
           VALUES (?, 'outbound_sms', 0, 'Twilio SMS', ?, ?, ?)""",
        (int(deal_id), body[:1000], sid, ts),
    )
    conn.execute(
        """UPDATE acquisition_deals
           SET sms_sent_at = ?,
               stage = CASE WHEN stage = 'queued' THEN 'pursuing' ELSE stage END,
               updated_at = ?
           WHERE id = ?""",
        (ts, ts, int(deal_id)),
    )
    conn.commit()


def record_form_submitted(conn: sqlite3.Connection, deal_id: int, form_url: str, note: str = "", now: str | None = None) -> None:
    ensure_tables(conn)
    ts = now or _now()
    conn.execute(
        """INSERT INTO acquisition_messages (deal_id, direction, step, subject, body, message_id, created_at)
           VALUES (?, 'outbound_form', 0, 'Broker Contact Form', ?, ?, ?)""",
        (int(deal_id), note[:1000], form_url[:300], ts),
    )
    conn.execute(
        """UPDATE acquisition_deals
           SET form_submitted_at = ?,
               stage = CASE WHEN stage = 'queued' THEN 'pursuing' ELSE stage END,
               updated_at = ?
           WHERE id = ?""",
        (ts, ts, int(deal_id)),
    )
    conn.commit()


def record_auto_reply(conn: sqlite3.Connection, deal_id: int, subject: str, body: str, message_id: str = "", now: str | None = None) -> None:
    ensure_tables(conn)
    ts = now or _now()
    conn.execute(
        """INSERT INTO acquisition_messages (deal_id, direction, step, subject, body, message_id, classification, created_at)
           VALUES (?, 'outbound_auto_reply', 0, ?, ?, ?, 'buyer_profile', ?)""",
        (int(deal_id), subject, body[:4000], message_id, ts),
    )
    conn.execute(
        "UPDATE acquisition_deals SET auto_replied_at = ?, updated_at = ? WHERE id = ?",
        (ts, ts, int(deal_id)),
    )
    conn.commit()


def record_inbound_reply(
    conn: sqlite3.Connection,
    deal_id: int,
    *,
    subject: str,
    body: str,
    message_id: str,
    classification: str,
    alerted: bool,
    now: str | None = None,
) -> None:
    ensure_tables(conn)
    ts = now or _now()
    stage_map = {
        "interested": "interested",
        "info_requested": "info_requested",
        "declined": "declined",
        "opt_out": "opt_out",
    }
    new_stage = stage_map.get(classification, "info_requested")
    snippet = " ".join(str(body or "").split())[:500]
    conn.execute(
        """INSERT INTO acquisition_messages (deal_id, direction, step, subject, body, message_id, classification, created_at)
           VALUES (?, 'inbound', 0, ?, ?, ?, ?, ?)""",
        (int(deal_id), subject, body[:6000], message_id, classification, ts),
    )
    conn.execute(
        """UPDATE acquisition_deals
           SET stage = ?,
               reply_classification = ?,
               reply_snippet = ?,
               replied_at = ?,
               alerted_at = CASE WHEN ? THEN ? ELSE alerted_at END,
               next_send_at = '',
               updated_at = ?
           WHERE id = ?""",
        (new_stage, classification, snippet, ts, 1 if alerted else 0, ts, ts, int(deal_id)),
    )
    conn.commit()


def has_seen_inbound_message(conn: sqlite3.Connection, message_id: str) -> bool:
    if not message_id:
        return False
    ensure_tables(conn)
    row = conn.execute(
        "SELECT 1 FROM acquisition_messages WHERE direction = 'inbound' AND message_id = ? LIMIT 1",
        (message_id,),
    ).fetchone()
    return row is not None


def sent_today_count(conn: sqlite3.Connection, day_prefix: str | None = None) -> int:
    ensure_tables(conn)
    prefix = day_prefix or datetime.now().strftime("%Y-%m-%d")
    row = conn.execute(
        "SELECT COUNT(*) FROM acquisition_messages WHERE direction = 'outbound' AND created_at LIKE ?",
        (prefix + "%",),
    ).fetchone()
    return int(row[0] or 0)


def record_run(
    conn: sqlite3.Connection,
    *,
    kind: str,
    query: str = "",
    found_count: int = 0,
    new_count: int = 0,
    sent_count: int = 0,
    replies_count: int = 0,
    alerts_count: int = 0,
    outcome: str = "ok",
    detail: str = "",
    started_at: str | None = None,
    ended_at: str | None = None,
) -> None:
    ensure_tables(conn)
    now = _now()
    conn.execute(
        """INSERT INTO acquisition_runs
           (kind, query, found_count, new_count, sent_count, replies_count, alerts_count, outcome, detail, started_at, ended_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (kind, query[:300], found_count, new_count, sent_count, replies_count, alerts_count, outcome, detail[:400], started_at or now, ended_at or now),
    )
    conn.commit()


def last_scan_time(conn: sqlite3.Connection) -> str | None:
    ensure_tables(conn)
    row = conn.execute(
        "SELECT ended_at FROM acquisition_runs WHERE kind = 'scan' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return str(row["ended_at"]) if row else None


def last_digest_date(conn: sqlite3.Connection) -> str:
    ensure_tables(conn)
    row = conn.execute(
        "SELECT started_at FROM acquisition_runs WHERE kind = 'digest' AND outcome = 'ok' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return str(row["started_at"])[:10] if row else ""


def recent_runs(conn: sqlite3.Connection, limit: int = 12) -> list[dict[str, Any]]:
    ensure_tables(conn)
    rows = conn.execute(
        "SELECT * FROM acquisition_runs ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
    ).fetchall()
    return [dict(r) for r in rows]


# --- Subsidiaries & Holding-Company Health ---

def upsert_subsidiary(conn: sqlite3.Connection, data: dict[str, Any], *, now: str | None = None) -> int:
    ensure_tables(conn)
    ts = now or _now()
    name = str(data.get("name") or "").strip()[:140]
    if not name:
        raise ValueError("Subsidiary name is required")
    industry = str(data.get("industry") or "").strip()[:140]
    status = str(data.get("status") or "active").strip().lower()
    if status not in ("active", "ramping", "paused", "sold"):
        status = "active"
    rev = max(0, int(underwriter.parse_money(data.get("monthly_revenue")) or 0))
    exp = max(0, int(underwriter.parse_money(data.get("monthly_expenses")) or 0))
    res = max(0, int(underwriter.parse_money(data.get("cash_reserve")) or 0))
    mgr = str(data.get("manager_name") or "").strip()[:100]
    try:
        auto_score = max(1, min(10, int(float(str(data.get("autonomy_score") or "5").strip()))))
    except (ValueError, TypeError):
        auto_score = 5
    notes = str(data.get("notes") or "").strip()[:600]

    existing = conn.execute("SELECT id FROM acquisition_subsidiaries WHERE LOWER(name) = LOWER(?)", (name,)).fetchone()
    if existing:
        sid = int(existing["id"])
        conn.execute(
            """UPDATE acquisition_subsidiaries
               SET name = ?, industry = ?, status = ?, monthly_revenue = ?, monthly_expenses = ?,
                   cash_reserve = ?, manager_name = ?, autonomy_score = ?, notes = ?, updated_at = ?
               WHERE id = ?""",
            (name, industry, status, rev, exp, res, mgr, auto_score, notes, ts, sid),
        )
        conn.commit()
        return sid

    cur = conn.execute(
        """INSERT INTO acquisition_subsidiaries
           (name, industry, status, monthly_revenue, monthly_expenses, cash_reserve, manager_name, autonomy_score, notes, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (name, industry, status, rev, exp, res, mgr, auto_score, notes, ts),
    )
    conn.commit()
    return int(cur.lastrowid)


def list_subsidiaries(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure_tables(conn)
    rows = conn.execute("SELECT * FROM acquisition_subsidiaries ORDER BY status ASC, name ASC").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["monthly_net"] = int(d["monthly_revenue"]) - int(d["monthly_expenses"])
        d["margin_pct"] = round((d["monthly_net"] / d["monthly_revenue"]) * 100.0, 1) if d["monthly_revenue"] > 0 else 0.0
        out.append(d)
    return out


def delete_subsidiary(conn: sqlite3.Connection, sub_id: int) -> None:
    ensure_tables(conn)
    conn.execute("DELETE FROM acquisition_subsidiaries WHERE id = ?", (int(sub_id),))
    conn.commit()


def subsidiary_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    subs = list_subsidiaries(conn)
    active = [s for s in subs if s["status"] in ("active", "ramping")]
    total_rev = sum(s["monthly_revenue"] for s in active)
    total_exp = sum(s["monthly_expenses"] for s in active)
    total_net = total_rev - total_exp
    total_res = sum(s["cash_reserve"] for s in active)
    avg_auto = round(sum(s["autonomy_score"] for s in active) / len(active), 1) if active else 0.0
    return {
        "count": len(active),
        "monthly_revenue": total_rev,
        "monthly_expenses": total_exp,
        "monthly_net": total_net,
        "cash_reserve": total_res,
        "avg_autonomy": avg_auto,
    }


def summary_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_tables(conn)
    counts: dict[str, Any] = {
        "total": 0,
        "queued": 0,
        "pursuing": 0,
        "interested": 0,
        "info_requested": 0,
        "under_contract": 0,
        "declined": 0,
        "zero_down": 0,
        "cash_flow_positive": 0,
        "overpriced": 0,
        "sms_sent": 0,
        "forms_submitted": 0,
        "with_email": 0,
        "sent_today": sent_today_count(conn),
    }
    for row in conn.execute("SELECT stage, COUNT(*) AS n FROM acquisition_deals GROUP BY stage").fetchall():
        st = str(row["stage"] or "")
        n = int(row["n"] or 0)
        counts["total"] += n
        if st in counts:
            counts[st] = n
    counts["zero_down"] = int(conn.execute("SELECT COUNT(*) FROM acquisition_deals WHERE zero_down = 1 AND stage NOT IN ('declined', 'opt_out')").fetchone()[0] or 0)
    counts["cash_flow_positive"] = int(conn.execute("SELECT COUNT(*) FROM acquisition_deals WHERE underwrite_verdict = 'CASH_FLOW_POSITIVE' AND stage NOT IN ('declined', 'opt_out')").fetchone()[0] or 0)
    counts["overpriced"] = int(conn.execute("SELECT COUNT(*) FROM acquisition_deals WHERE underwrite_verdict = 'OVERPRICED'").fetchone()[0] or 0)
    counts["sms_sent"] = int(conn.execute("SELECT COUNT(*) FROM acquisition_deals WHERE sms_sent_at != ''").fetchone()[0] or 0)
    counts["forms_submitted"] = int(conn.execute("SELECT COUNT(*) FROM acquisition_deals WHERE form_submitted_at != ''").fetchone()[0] or 0)
    counts["with_email"] = int(conn.execute("SELECT COUNT(*) FROM acquisition_deals WHERE broker_email != ''").fetchone()[0] or 0)
    sub_sum = subsidiary_summary(conn)
    counts["subsidiaries_count"] = sub_sum["count"]
    counts["subsidiary_net_monthly"] = sub_sum["monthly_net"]
    return counts


# --- Due-Diligence Checklist & Red-Flag Audits ---

def ensure_diligence_checklist(conn: sqlite3.Connection, deal_id: int) -> list[dict[str, Any]]:
    from acquisitions import diligence
    ensure_tables(conn)
    ts = _now()
    for key, label in diligence.DEFAULT_CHECKLIST:
        conn.execute(
            """INSERT OR IGNORE INTO acquisition_diligence (deal_id, item_key, label, status, note, updated_at)
               VALUES (?, ?, ?, 'open', '', ?)""",
            (int(deal_id), key, label, ts),
        )
    conn.commit()
    return list_diligence_items(conn, deal_id)


def list_diligence_items(conn: sqlite3.Connection, deal_id: int) -> list[dict[str, Any]]:
    ensure_tables(conn)
    rows = conn.execute(
        "SELECT * FROM acquisition_diligence WHERE deal_id = ? ORDER BY id ASC",
        (int(deal_id),),
    ).fetchall()
    return [dict(r) for r in rows]


def set_diligence_item_status(conn: sqlite3.Connection, deal_id: int, item_key: str, status: str, note: str = "") -> None:
    ensure_tables(conn)
    st_val = status if status in ("open", "done", "flagged") else "open"
    conn.execute(
        "UPDATE acquisition_diligence SET status = ?, note = ?, updated_at = ? WHERE deal_id = ? AND item_key = ?",
        (st_val, str(note or "")[:400], _now(), int(deal_id), str(item_key)),
    )
    conn.commit()


def save_audit(conn: sqlite3.Connection, deal_id: int, audit: dict[str, Any], source_name: str = "") -> int:
    ensure_tables(conn)
    cur = conn.execute(
        """INSERT INTO acquisition_audits (deal_id, verdict, risk_score, red_flags_json, positives_json, source_name, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            int(deal_id),
            str(audit.get("verdict") or "CAUTION"),
            int(audit.get("risk_score") or 0),
            json.dumps(audit.get("red_flags") or []),
            json.dumps(audit.get("positives") or []),
            str(source_name or "")[:160],
            _now(),
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def latest_audit(conn: sqlite3.Connection, deal_id: int) -> dict[str, Any] | None:
    ensure_tables(conn)
    row = conn.execute(
        "SELECT * FROM acquisition_audits WHERE deal_id = ? ORDER BY id DESC LIMIT 1",
        (int(deal_id),),
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["red_flags"] = json.loads(d.get("red_flags_json") or "[]")
    except Exception:
        d["red_flags"] = []
    try:
        d["positives"] = json.loads(d.get("positives_json") or "[]")
    except Exception:
        d["positives"] = []
    return d


# --- Seller-Note Ledger ---

def upsert_seller_note(conn: sqlite3.Connection, data: dict[str, Any], *, now: str | None = None) -> int:
    ensure_tables(conn)
    ts = now or _now()
    deal_title = str(data.get("deal_title") or "").strip()[:160]
    lender = str(data.get("lender_name") or "").strip()[:140]
    if not deal_title or not lender:
        raise ValueError("Deal title and seller/lender name are required")
    orig = max(0, int(underwriter.parse_money(data.get("original_principal")) or 0))
    bal = max(0, int(underwriter.parse_money(data.get("current_balance")) or orig))
    try:
        rate = max(0.0, min(25.0, float(str(data.get("interest_rate_pct") or "7.0"))))
    except ValueError:
        rate = 7.0
    pmt = max(0, int(underwriter.parse_money(data.get("monthly_payment")) or 0))
    if pmt == 0 and bal > 0:
        pmt = int(round(underwriter.monthly_amortized_payment(bal, rate, 10)))
    try:
        due_day = max(1, min(28, int(float(str(data.get("due_day") or "1").strip()))))
    except (ValueError, TypeError):
        due_day = 1
    balloon = str(data.get("balloon_date") or "").strip()[:10]
    sub_raw = str(data.get("subsidiary_id") or "").strip()
    sub_id = int(sub_raw) if sub_raw.isdigit() else None
    notes_txt = str(data.get("notes") or "").strip()[:500]

    cur = conn.execute(
        """INSERT INTO acquisition_seller_notes
           (subsidiary_id, lender_name, deal_title, original_principal, current_balance,
            interest_rate_pct, monthly_payment, due_day, balloon_date, status, notes, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,'active',?,?)""",
        (sub_id, lender, deal_title, orig, bal, rate, pmt, due_day, balloon, notes_txt, ts),
    )
    conn.commit()
    return int(cur.lastrowid)


def list_seller_notes(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure_tables(conn)
    rows = conn.execute(
        """SELECT n.*, COALESCE(s.name, '') AS subsidiary_name
           FROM acquisition_seller_notes n
           LEFT JOIN acquisition_subsidiaries s ON s.id = n.subsidiary_id
           ORDER BY CASE n.status WHEN 'active' THEN 0 ELSE 1 END, n.due_day ASC, n.id DESC"""
    ).fetchall()
    return [dict(r) for r in rows]


def record_note_payment(conn: sqlite3.Connection, note_id: int, *, now: str | None = None) -> dict[str, Any]:
    """Record one monthly seller-note payment, splitting interest & principal cleanly."""
    ensure_tables(conn)
    row = conn.execute("SELECT * FROM acquisition_seller_notes WHERE id = ?", (int(note_id),)).fetchone()
    if not row:
        raise ValueError("Seller note not found")
    n = dict(row)
    bal = int(n["current_balance"] or 0)
    pmt = int(n["monthly_payment"] or 0)
    rate = float(n["interest_rate_pct"] or 0.0)
    interest = int(round(bal * (rate / 100.0) / 12.0))
    principal_paid = max(0, pmt - interest)
    new_bal = max(0, bal - principal_paid)
    new_status = "paid_off" if new_bal == 0 else "active"
    ts = now or _now()
    conn.execute(
        """UPDATE acquisition_seller_notes
           SET current_balance = ?, status = ?, last_paid_at = ?, updated_at = ?
           WHERE id = ?""",
        (new_bal, new_status, ts, ts, int(note_id)),
    )
    conn.commit()
    return {
        "note_id": int(note_id),
        "payment": pmt,
        "interest_paid": interest,
        "principal_paid": principal_paid,
        "new_balance": new_bal,
        "status": new_status,
    }


def delete_seller_note(conn: sqlite3.Connection, note_id: int) -> None:
    ensure_tables(conn)
    conn.execute("DELETE FROM acquisition_seller_notes WHERE id = ?", (int(note_id),))
    conn.commit()


def last_guardrail_alert_date(conn: sqlite3.Connection) -> str:
    ensure_tables(conn)
    row = conn.execute(
        "SELECT started_at FROM acquisition_runs WHERE kind = 'guardrails' AND outcome = 'ok' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return str(row["started_at"])[:10] if row else ""
