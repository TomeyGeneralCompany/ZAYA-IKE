"""SQLite persistence for El Grande Stock Trader (watchlist, live movers, orders, Long/Short simulator & trailing stops)."""

from __future__ import annotations

from datetime import datetime
import json
import sqlite3
from typing import Any

from storage import store as base_store

DEFAULT_WATCHLIST: tuple[tuple[str, str], ...] = (
    ("SPY", "S&P 500 Core Index ETF"),
    ("QQQ", "Nasdaq-100 Growth ETF"),
    ("TQQQ", "3x Bull Nasdaq-100 (Short-Term)"),
    ("SQQQ", "3x Inverse Nasdaq-100 (Short Proxy)"),
    ("SOXL", "3x Bull Semiconductors"),
    ("SOXS", "3x Inverse Semiconductors"),
    ("NVDA", "NVIDIA Corp."),
    ("TSLA", "Tesla Inc."),
    ("SCHD", "US Dividend Equity ETF (Long-Term)"),
    ("VOO", "Vanguard S&P 500 ETF (Long-Term)"),
)

DDL = """
CREATE TABLE IF NOT EXISTS trading_watchlist (
    symbol TEXT PRIMARY KEY,
    label TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    is_mover INTEGER NOT NULL DEFAULT 0,
    last_price REAL NOT NULL DEFAULT 0.0,
    change_pct REAL NOT NULL DEFAULT 0.0,
    sma20 REAL NOT NULL DEFAULT 0.0,
    sma50 REAL NOT NULL DEFAULT 0.0,
    vwap REAL NOT NULL DEFAULT 0.0,
    rvol REAL NOT NULL DEFAULT 1.0,
    atr_pct REAL NOT NULL DEFAULT 0.0,
    rsi14 REAL NOT NULL DEFAULT 50.0,
    conviction INTEGER NOT NULL DEFAULT 0,
    last_signal TEXT NOT NULL DEFAULT 'HOLD',
    signal_reason TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS trading_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'sim',
    strategy TEXT NOT NULL DEFAULT 'intraday_scalp_both',
    notional_usd REAL NOT NULL DEFAULT 0.0,
    qty REAL NOT NULL DEFAULT 0.0,
    fill_price REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'filled',
    broker_order_id TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trading_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'sim',
    scanned_count INTEGER NOT NULL DEFAULT 0,
    orders_count INTEGER NOT NULL DEFAULT 0,
    blocked_count INTEGER NOT NULL DEFAULT 0,
    outcome TEXT NOT NULL DEFAULT 'ok',
    detail TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trading_sim_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    cash REAL NOT NULL DEFAULT 1.0,
    starting_equity REAL NOT NULL DEFAULT 1.0,
    day_start_equity REAL NOT NULL DEFAULT 1.0,
    day_date TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS trading_profit_sweeps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL DEFAULT 'sim',
    equity_before REAL NOT NULL DEFAULT 0.0,
    swept_usd REAL NOT NULL DEFAULT 0.0,
    retained_base_usd REAL NOT NULL DEFAULT 1.0,
    target_usd REAL NOT NULL DEFAULT 100.0,
    action TEXT NOT NULL DEFAULT 'flatten_sweep_pause',
    status TEXT NOT NULL DEFAULT 'swept',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trading_sim_positions (
    symbol TEXT PRIMARY KEY,
    side TEXT NOT NULL DEFAULT 'long',
    qty REAL NOT NULL DEFAULT 0.0,
    avg_entry_price REAL NOT NULL DEFAULT 0.0,
    last_price REAL NOT NULL DEFAULT 0.0,
    peak_price REAL NOT NULL DEFAULT 0.0,
    opened_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS trading_position_peaks (
    symbol TEXT PRIMARY KEY,
    side TEXT NOT NULL DEFAULT 'long',
    peak_price REAL NOT NULL DEFAULT 0.0,
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS trading_macro_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    regime TEXT NOT NULL DEFAULT 'BALANCED',
    summary TEXT NOT NULL DEFAULT '',
    vix REAL NOT NULL DEFAULT 16.0,
    vol_stop_mult REAL NOT NULL DEFAULT 1.0,
    macro_json TEXT NOT NULL DEFAULT '{}',
    sec_8k_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS trading_closed_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL DEFAULT 'sim',
    symbol TEXT NOT NULL,
    side TEXT NOT NULL DEFAULT 'long',
    setup_tag TEXT NOT NULL DEFAULT '',
    sector TEXT NOT NULL DEFAULT '',
    session_bucket TEXT NOT NULL DEFAULT '',
    entry_price REAL NOT NULL DEFAULT 0.0,
    exit_price REAL NOT NULL DEFAULT 0.0,
    qty REAL NOT NULL DEFAULT 0.0,
    pnl_usd REAL NOT NULL DEFAULT 0.0,
    pnl_pct REAL NOT NULL DEFAULT 0.0,
    r_multiple REAL NOT NULL DEFAULT 0.0,
    hold_minutes REAL NOT NULL DEFAULT 0.0,
    exit_reason TEXT NOT NULL DEFAULT '',
    thesis_text TEXT NOT NULL DEFAULT '',
    closed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trading_orders_created ON trading_orders(created_at);
CREATE INDEX IF NOT EXISTS idx_trading_orders_symbol ON trading_orders(symbol);
CREATE INDEX IF NOT EXISTS idx_trading_closed_mode ON trading_closed_trades(mode, closed_at);
CREATE INDEX IF NOT EXISTS idx_trading_closed_setup ON trading_closed_trades(setup_tag, session_bucket);

CREATE TABLE IF NOT EXISTS trading_sprinter_sessions (
    session_date          TEXT NOT NULL,
    mode                  TEXT NOT NULL,
    starting_equity       REAL NOT NULL DEFAULT 1.0,
    realized_pl           REAL NOT NULL DEFAULT 0.0,
    sprinter_symbols_json TEXT NOT NULL DEFAULT '[]',
    locked                INTEGER NOT NULL DEFAULT 0,
    locked_reason         TEXT NOT NULL DEFAULT '',
    locked_at             TEXT NOT NULL DEFAULT '',
    updated_at            TEXT NOT NULL,
    PRIMARY KEY (session_date, mode)
);

CREATE TABLE IF NOT EXISTS trading_premarket_cache (
    session_date     TEXT NOT NULL,
    symbol           TEXT NOT NULL,
    label            TEXT NOT NULL DEFAULT '',
    price            REAL NOT NULL DEFAULT 0.0,
    change_pct       REAL NOT NULL DEFAULT 0.0,
    vol_accel        REAL NOT NULL DEFAULT 1.0,
    spread_pct       REAL NOT NULL DEFAULT 0.05,
    days_to_cover    REAL NOT NULL DEFAULT 0.0,
    causal_bias      INTEGER NOT NULL DEFAULT 0,
    catalyst_summary TEXT NOT NULL DEFAULT '',
    rank_score       REAL NOT NULL DEFAULT 0.0,
    source           TEXT NOT NULL DEFAULT '',
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (session_date, symbol)
);

CREATE TABLE IF NOT EXISTS trading_causal_events (
    event_key         TEXT PRIMARY KEY,
    event_type        TEXT NOT NULL DEFAULT 'macro',
    headline          TEXT NOT NULL,
    source            TEXT NOT NULL DEFAULT '',
    polarity          INTEGER NOT NULL DEFAULT 0,
    urgency           TEXT NOT NULL DEFAULT 'intraday',
    demographic_group TEXT NOT NULL DEFAULT '',
    mechanism         TEXT NOT NULL DEFAULT '',
    immediacy         TEXT NOT NULL DEFAULT 'intraday',
    raw_json          TEXT NOT NULL DEFAULT '{}',
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trading_causal_edges (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    event_key         TEXT NOT NULL,
    demographic_y     TEXT NOT NULL DEFAULT '',
    ticker_z          TEXT NOT NULL,
    direction         INTEGER NOT NULL DEFAULT 1,
    exposure_weight   REAL NOT NULL DEFAULT 1.0,
    causal_bias_score INTEGER NOT NULL DEFAULT 0,
    rationale         TEXT NOT NULL DEFAULT '',
    expires_at        TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL,
    UNIQUE(event_key, ticker_z)
);

CREATE INDEX IF NOT EXISTS idx_causal_edges_ticker ON trading_causal_edges(ticker_z, expires_at);

"""

_WL_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("is_mover", "INTEGER NOT NULL DEFAULT 0"),
    ("vwap", "REAL NOT NULL DEFAULT 0.0"),
    ("rvol", "REAL NOT NULL DEFAULT 1.0"),
    ("atr_pct", "REAL NOT NULL DEFAULT 0.0"),
    ("conviction", "INTEGER NOT NULL DEFAULT 0"),
    ("intel_score", "INTEGER NOT NULL DEFAULT 0"),
    ("catalyst_summary", "TEXT NOT NULL DEFAULT ''"),
    ("days_to_cover", "REAL NOT NULL DEFAULT 0.0"),
    ("sector", "TEXT NOT NULL DEFAULT ''"),
)

_POS_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("side", "TEXT NOT NULL DEFAULT 'long'"),
    ("peak_price", "REAL NOT NULL DEFAULT 0.0"),
)

_PEAK_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("opened_at", "TEXT NOT NULL DEFAULT ''"),
    ("entry_price", "REAL NOT NULL DEFAULT 0.0"),
    ("setup_tag", "TEXT NOT NULL DEFAULT ''"),
    ("sector", "TEXT NOT NULL DEFAULT ''"),
    ("session_bucket", "TEXT NOT NULL DEFAULT ''"),
    ("target_price", "REAL NOT NULL DEFAULT 0.0"),
    ("stop_price", "REAL NOT NULL DEFAULT 0.0"),
    ("est_minutes", "INTEGER NOT NULL DEFAULT 0"),
    ("conviction", "INTEGER NOT NULL DEFAULT 0"),
    ("thesis_text", "TEXT NOT NULL DEFAULT ''"),
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect(db_path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path) if db_path is not None else base_store.connect()
    conn.row_factory = sqlite3.Row
    ensure_tables(conn)
    return conn


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(DDL)
    wl_cols = {r[1] for r in conn.execute("PRAGMA table_info(trading_watchlist)").fetchall()}
    for col, coldef in _WL_MIGRATIONS:
        if col not in wl_cols:
            conn.execute(f"ALTER TABLE trading_watchlist ADD COLUMN {col} {coldef}")
    pos_cols = {r[1] for r in conn.execute("PRAGMA table_info(trading_sim_positions)").fetchall()}
    for col, coldef in _POS_MIGRATIONS:
        if col not in pos_cols:
            conn.execute(f"ALTER TABLE trading_sim_positions ADD COLUMN {col} {coldef}")
    pk_cols = {r[1] for r in conn.execute("PRAGMA table_info(trading_position_peaks)").fetchall()}
    for col, coldef in _PEAK_MIGRATIONS:
        if col not in pk_cols:
            conn.execute(f"ALTER TABLE trading_position_peaks ADD COLUMN {col} {coldef}")

    ts = _now()
    today = ts[:10]
    row = conn.execute("SELECT id FROM trading_sim_state WHERE id = 1").fetchone()
    if not row:
        conn.execute(
            """INSERT INTO trading_sim_state (id, cash, starting_equity, day_start_equity, day_date, updated_at)
               VALUES (1, 1.0, 1.0, 1.0, ?, ?)""",
            (today, ts),
        )
    wl_count = conn.execute("SELECT COUNT(*) FROM trading_watchlist").fetchone()[0]
    if wl_count == 0:
        for sym, label in DEFAULT_WATCHLIST:
            conn.execute(
                "INSERT OR IGNORE INTO trading_watchlist (symbol, label, active, is_mover, updated_at) VALUES (?, ?, 1, 0, ?)",
                (sym, label, ts),
            )
    conn.commit()


def clean_symbol(raw: str) -> str:
    sym = "".join(ch for ch in str(raw or "").upper().strip() if ch.isalnum() or ch in (".", "-"))
    return sym[:10]


def list_watchlist(conn: sqlite3.Connection, *, active_only: bool = False) -> list[dict[str, Any]]:
    ensure_tables(conn)
    sql = "SELECT * FROM trading_watchlist"
    if active_only:
        sql += " WHERE active = 1"
    sql += (
        " ORDER BY CASE last_signal WHEN 'BUY' THEN 0 WHEN 'SHORT' THEN 1 WHEN 'SELL' THEN 2 ELSE 3 END,"
        " ABS(conviction) DESC, symbol ASC"
    )
    return [dict(r) for r in conn.execute(sql).fetchall()]


def upsert_watchlist_symbol(conn: sqlite3.Connection, symbol: str, label: str = "", *, is_mover: bool = False) -> str:
    ensure_tables(conn)
    sym = clean_symbol(symbol)
    if not sym:
        raise ValueError("Valid ticker symbol is required (e.g. SPY, NVDA, SQQQ)")
    ts = _now()
    conn.execute(
        """INSERT INTO trading_watchlist (symbol, label, active, is_mover, updated_at)
           VALUES (?, ?, 1, ?, ?)
           ON CONFLICT(symbol) DO UPDATE SET
             label = CASE WHEN excluded.label != '' THEN excluded.label ELSE label END,
             active = 1,
             updated_at = excluded.updated_at""",
        (sym, str(label or "")[:80], 1 if is_mover else 0, ts),
    )
    conn.commit()
    return sym


def clear_stale_movers(conn: sqlite3.Connection, keep_symbols: set[str]) -> None:
    """Keep auto-discovered mover list lean while preserving user-pinned watchlist symbols & open positions."""
    ensure_tables(conn)
    rows = conn.execute("SELECT symbol FROM trading_watchlist WHERE is_mover = 1").fetchall()
    for r in rows:
        sym = r["symbol"]
        if sym not in keep_symbols:
            conn.execute("DELETE FROM trading_watchlist WHERE symbol = ? AND is_mover = 1", (sym,))
    conn.commit()


def remove_watchlist_symbol(conn: sqlite3.Connection, symbol: str) -> None:
    ensure_tables(conn)
    sym = clean_symbol(symbol)
    if sym:
        conn.execute("DELETE FROM trading_watchlist WHERE symbol = ?", (sym,))
        conn.commit()


def update_watchlist_quote(
    conn: sqlite3.Connection,
    symbol: str,
    *,
    last_price: float,
    change_pct: float,
    sma20: float,
    sma50: float,
    rsi14: float,
    signal: str,
    reason: str,
    vwap: float = 0.0,
    rvol: float = 1.0,
    atr_pct: float = 0.0,
    conviction: int = 0,
    intel_score: int = 0,
    catalyst_summary: str = "",
    days_to_cover: float = 0.0,
    sector: str = "",
) -> None:
    ensure_tables(conn)
    ts = _now()
    sym = clean_symbol(symbol)
    px = round(float(last_price), 4)
    conn.execute(
        """UPDATE trading_watchlist
           SET last_price = ?, change_pct = ?, sma20 = ?, sma50 = ?,
               vwap = ?, rvol = ?, atr_pct = ?, rsi14 = ?, conviction = ?,
               intel_score = ?, catalyst_summary = ?, days_to_cover = ?, sector = ?,
               last_signal = ?, signal_reason = ?, updated_at = ?
           WHERE symbol = ?""",
        (
            px,
            round(float(change_pct), 2),
            round(float(sma20), 4),
            round(float(sma50), 4),
            round(float(vwap), 4),
            round(float(rvol), 2),
            round(float(atr_pct), 2),
            round(float(rsi14), 2),
            int(conviction),
            int(intel_score),
            str(catalyst_summary or "")[:260],
            round(float(days_to_cover), 2),
            str(sector or "")[:60],
            str(signal or "HOLD").upper()[:12],
            str(reason or "")[:240],
            ts,
            sym,
        ),
    )
    # Keep simulator position mark-to-market price & favorable peak fresh
    pos = conn.execute("SELECT side, peak_price FROM trading_sim_positions WHERE symbol = ?", (sym,)).fetchone()
    if pos:
        side = str(pos["side"] or "long")
        prev_pk = float(pos["peak_price"] or px)
        new_pk = max(prev_pk, px) if side == "long" else min(prev_pk, px) if prev_pk > 0 else px
        conn.execute(
            "UPDATE trading_sim_positions SET last_price = ?, peak_price = ?, updated_at = ? WHERE symbol = ?",
            (px, new_pk, ts, sym),
        )
    conn.commit()


def update_position_peak(conn: sqlite3.Connection, symbol: str, side: str, current_price: float) -> float:
    """Track highest price (for longs) or lowest price (for shorts) for trailing-stop protection."""
    ensure_tables(conn)
    sym = clean_symbol(symbol)
    s = "short" if str(side).lower() == "short" else "long"
    px = float(current_price)
    if px <= 0:
        return 0.0
    row = conn.execute("SELECT side, peak_price FROM trading_position_peaks WHERE symbol = ?", (sym,)).fetchone()
    if not row or str(row["side"]) != s or float(row["peak_price"] or 0.0) <= 0:
        peak = px
    else:
        prev = float(row["peak_price"])
        peak = max(prev, px) if s == "long" else min(prev, px)
    conn.execute(
        """INSERT INTO trading_position_peaks (symbol, side, peak_price, updated_at)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(symbol) DO UPDATE SET side = excluded.side, peak_price = excluded.peak_price, updated_at = excluded.updated_at""",
        (sym, s, round(peak, 4), _now()),
    )
    conn.commit()
    return round(peak, 4)


def clear_position_peak(conn: sqlite3.Connection, symbol: str) -> None:
    ensure_tables(conn)
    conn.execute("DELETE FROM trading_position_peaks WHERE symbol = ?", (clean_symbol(symbol),))
    conn.commit()


def save_position_context(
    conn: sqlite3.Connection,
    symbol: str,
    *,
    side: str,
    entry_price: float,
    setup_tag: str = "",
    sector: str = "",
    session_bucket: str = "",
    target_price: float = 0.0,
    stop_price: float = 0.0,
    est_minutes: int = 0,
    conviction: int = 0,
    thesis_text: str = "",
    opened_at: str | None = None,
) -> None:
    """Persist open position entry timestamp, target/stop levels, and 1-sentence trade thesis."""
    ensure_tables(conn)
    sym = clean_symbol(symbol)
    s = "short" if str(side).lower() == "short" else "long"
    ts = opened_at or _now()
    px = round(float(entry_price or 0.0), 4)
    conn.execute(
        """INSERT INTO trading_position_peaks
           (symbol, side, peak_price, updated_at, opened_at, entry_price, setup_tag, sector,
            session_bucket, target_price, stop_price, est_minutes, conviction, thesis_text)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(symbol) DO UPDATE SET
             side = excluded.side,
             peak_price = CASE WHEN peak_price > 0 THEN peak_price ELSE excluded.peak_price END,
             updated_at = excluded.updated_at,
             opened_at = CASE WHEN opened_at != '' THEN opened_at ELSE excluded.opened_at END,
             entry_price = excluded.entry_price,
             setup_tag = excluded.setup_tag,
             sector = excluded.sector,
             session_bucket = excluded.session_bucket,
             target_price = excluded.target_price,
             stop_price = excluded.stop_price,
             est_minutes = excluded.est_minutes,
             conviction = excluded.conviction,
             thesis_text = excluded.thesis_text""",
        (
            sym, s, px, _now(), ts, px,
            str(setup_tag or "")[:60], str(sector or "")[:60], str(session_bucket or "")[:24],
            round(float(target_price or 0.0), 4), round(float(stop_price or 0.0), 4),
            int(est_minutes or 0), int(conviction or 0), str(thesis_text or "")[:400],
        ),
    )
    conn.commit()


def get_position_context(conn: sqlite3.Connection, symbol: str) -> dict[str, Any]:
    ensure_tables(conn)
    row = conn.execute("SELECT * FROM trading_position_peaks WHERE symbol = ?", (clean_symbol(symbol),)).fetchone()
    return dict(row) if row else {}


def list_position_contexts(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    ensure_tables(conn)
    rows = conn.execute("SELECT * FROM trading_position_peaks").fetchall()
    return {str(r["symbol"]): dict(r) for r in rows}


def record_order(
    conn: sqlite3.Connection,
    *,
    symbol: str,
    side: str,
    mode: str,
    strategy: str,
    notional_usd: float,
    qty: float,
    fill_price: float,
    status: str,
    broker_order_id: str = "",
    reason: str = "",
) -> int:
    ensure_tables(conn)
    cur = conn.execute(
        """INSERT INTO trading_orders
           (symbol, side, mode, strategy, notional_usd, qty, fill_price, status, broker_order_id, reason, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            clean_symbol(symbol),
            str(side).lower(),
            str(mode).lower(),
            str(strategy),
            round(float(notional_usd), 2),
            round(float(qty), 6),
            round(float(fill_price), 4),
            str(status),
            str(broker_order_id)[:80],
            str(reason)[:300],
            _now(),
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def list_orders(conn: sqlite3.Connection, *, limit: int = 40) -> list[dict[str, Any]]:
    ensure_tables(conn)
    rows = conn.execute("SELECT * FROM trading_orders ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)).fetchall()
    return [dict(r) for r in rows]


def orders_today_count(conn: sqlite3.Connection, *, mode: str = "") -> int:
    ensure_tables(conn)
    today = datetime.now().strftime("%Y-%m-%d")
    if mode:
        row = conn.execute(
            "SELECT COUNT(*) FROM trading_orders WHERE created_at LIKE ? AND mode = ? AND status NOT IN ('rejected', 'blocked')",
            (f"{today}%", mode),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT COUNT(*) FROM trading_orders WHERE created_at LIKE ? AND status NOT IN ('rejected', 'blocked')",
            (f"{today}%",),
        ).fetchone()
    return int(row[0]) if row else 0


def record_run(
    conn: sqlite3.Connection,
    *,
    kind: str,
    mode: str,
    scanned_count: int = 0,
    orders_count: int = 0,
    blocked_count: int = 0,
    outcome: str = "ok",
    detail: str = "",
    started_at: str | None = None,
    ended_at: str | None = None,
) -> int:
    ensure_tables(conn)
    st = started_at or _now()
    en = ended_at or _now()
    cur = conn.execute(
        """INSERT INTO trading_runs
           (kind, mode, scanned_count, orders_count, blocked_count, outcome, detail, started_at, ended_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (kind, mode, int(scanned_count), int(orders_count), int(blocked_count), outcome, str(detail)[:300], st, en),
    )
    conn.commit()
    return int(cur.lastrowid)


def recent_runs(conn: sqlite3.Connection, *, limit: int = 12) -> list[dict[str, Any]]:
    ensure_tables(conn)
    rows = conn.execute("SELECT * FROM trading_runs ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)).fetchall()
    return [dict(r) for r in rows]


# --- Two-Way (LONG & SHORT) Local Simulator Helpers ---

def sim_list_positions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure_tables(conn)
    rows = conn.execute("SELECT * FROM trading_sim_positions WHERE qty > 0.000001 ORDER BY symbol ASC").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        side = str(d.get("side") or "long").lower()
        qty = float(d["qty"])
        entry = float(d["avg_entry_price"])
        cur = float(d["last_price"] or entry)
        cost = qty * entry
        if side == "short":
            pnl = (entry - cur) * qty
            mv = max(0.0, cost + pnl)  # collateral + unrealized P&L
        else:
            mv = qty * cur
            pnl = mv - cost
        pnl_pct = (pnl / cost * 100.0) if cost > 0 else 0.0
        out.append({
            "symbol": d["symbol"],
            "side": side,
            "qty": round(qty, 6),
            "avg_entry_price": round(entry, 4),
            "current_price": round(cur, 4),
            "peak_price": round(float(d.get("peak_price") or cur), 4),
            "market_value": round(mv, 2),
            "unrealized_pl": round(pnl, 2),
            "unrealized_plpc": round(pnl_pct, 2),
            "opened_at": str(d.get("opened_at") or ""),
        })
    return out


def sim_get_account(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_tables(conn)
    st = dict(conn.execute("SELECT * FROM trading_sim_state WHERE id = 1").fetchone())
    positions = sim_list_positions(conn)
    pos_val = sum(p["market_value"] for p in positions)
    cash = float(st["cash"])
    equity = round(cash + pos_val, 2)
    today = datetime.now().strftime("%Y-%m-%d")
    day_start = float(st["day_start_equity"] or equity)
    if st.get("day_date") != today:
        day_start = equity
        conn.execute(
            "UPDATE trading_sim_state SET day_start_equity = ?, day_date = ?, updated_at = ? WHERE id = 1",
            (equity, today, _now()),
        )
        conn.commit()
    day_pl = round(equity - day_start, 2)
    day_pl_pct = round((day_pl / day_start * 100.0), 2) if day_start > 0 else 0.0
    starting = float(st["starting_equity"] or 100.0)
    total_pl = round(equity - starting, 2)
    total_pl_pct = round((total_pl / starting * 100.0), 2) if starting > 0 else 0.0
    return {
        "mode": "sim",
        "connected": True,
        "account_label": f"Built-In 2-Way Simulator (Start ${starting:,.2f})",
        "cash": round(cash, 2),
        "buying_power": round(cash, 2),
        "settled_cash": round(cash, 2),
        "account_type": "sim",
        "equity": equity,
        "starting_equity": round(starting, 2),
        "last_equity": round(day_start, 2),
        "day_pl": day_pl,
        "day_pl_pct": day_pl_pct,
        "total_pl": total_pl,
        "total_pl_pct": total_pl_pct,
        "positions_count": len(positions),
    }


def sim_open_position(conn: sqlite3.Connection, symbol: str, notional_usd: float, price: float, *, side: str = "long") -> dict[str, Any]:
    ensure_tables(conn)
    sym = clean_symbol(symbol)
    s = "short" if str(side).lower() == "short" else "long"
    if price <= 0 or notional_usd <= 0:
        raise ValueError("Price and order dollar amount must be positive")
    st = conn.execute("SELECT cash FROM trading_sim_state WHERE id = 1").fetchone()
    cash = float(st["cash"])
    if notional_usd > cash + 1e-6:
        raise ValueError(f"Insufficient simulator cash (${cash:,.2f} available)")
    notional_usd = min(notional_usd, cash)
    qty = notional_usd / price
    ts = _now()
    existing = conn.execute("SELECT side, qty, avg_entry_price FROM trading_sim_positions WHERE symbol = ?", (sym,)).fetchone()
    if existing and float(existing["qty"]) > 0 and str(existing["side"] or "long") != s:
        raise ValueError(f"Close existing {existing['side'].upper()} position in {sym} before opening {s.upper()}")
    if existing and float(existing["qty"]) > 0:
        old_qty = float(existing["qty"])
        old_entry = float(existing["avg_entry_price"])
        new_qty = old_qty + qty
        new_avg = ((old_qty * old_entry) + notional_usd) / new_qty
        conn.execute(
            "UPDATE trading_sim_positions SET qty = ?, avg_entry_price = ?, last_price = ?, updated_at = ? WHERE symbol = ?",
            (new_qty, new_avg, price, ts, sym),
        )
    else:
        conn.execute(
            """INSERT OR REPLACE INTO trading_sim_positions
               (symbol, side, qty, avg_entry_price, last_price, peak_price, opened_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (sym, s, qty, price, price, price, ts, ts),
        )
    conn.execute("UPDATE trading_sim_state SET cash = ?, updated_at = ? WHERE id = 1", (max(0.0, cash - notional_usd), ts))
    conn.commit()
    return {"symbol": sym, "side": s, "qty": round(qty, 6), "fill_price": round(price, 4), "notional_usd": round(notional_usd, 2)}


def sim_buy(conn: sqlite3.Connection, symbol: str, notional_usd: float, price: float) -> dict[str, Any]:
    return sim_open_position(conn, symbol, notional_usd, price, side="long")


def sim_short(conn: sqlite3.Connection, symbol: str, notional_usd: float, price: float) -> dict[str, Any]:
    return sim_open_position(conn, symbol, notional_usd, price, side="short")


def sim_close_position(conn: sqlite3.Connection, symbol: str, price: float) -> dict[str, Any]:
    ensure_tables(conn)
    sym = clean_symbol(symbol)
    pos = conn.execute("SELECT side, qty, avg_entry_price, last_price FROM trading_sim_positions WHERE symbol = ?", (sym,)).fetchone()
    if not pos or float(pos["qty"]) <= 0:
        raise ValueError(f"No open simulator position in {sym}")
    side = str(pos["side"] or "long").lower()
    qty = float(pos["qty"])
    entry = float(pos["avg_entry_price"])
    fill = price if price > 0 else float(pos["last_price"] or entry)
    if side == "short":
        pnl = (entry - fill) * qty
        returned_cash = max(0.0, (qty * entry) + pnl)
    else:
        pnl = (fill - entry) * qty
        returned_cash = qty * fill
    ts = _now()
    st = conn.execute("SELECT cash FROM trading_sim_state WHERE id = 1").fetchone()
    conn.execute("UPDATE trading_sim_state SET cash = ?, updated_at = ? WHERE id = 1", (float(st["cash"]) + returned_cash, ts))
    conn.execute("DELETE FROM trading_sim_positions WHERE symbol = ?", (sym,))
    conn.execute("DELETE FROM trading_position_peaks WHERE symbol = ?", (sym,))
    conn.commit()
    return {
        "symbol": sym,
        "closed_side": side,
        "qty": round(qty, 6),
        "fill_price": round(fill, 4),
        "notional_usd": round(returned_cash, 2),
        "realized_pl": round(pnl, 2),
    }


def sim_sell_all(conn: sqlite3.Connection, symbol: str, price: float) -> dict[str, Any]:
    return sim_close_position(conn, symbol, price)


def sim_reset(conn: sqlite3.Connection, starting_cash: float = 100.0) -> None:
    """Reset local simulator to any starting bankroll (down to $1.00 for the $1 -> $100 challenge!)."""
    ensure_tables(conn)
    ts = _now()
    amt = max(1.0, float(starting_cash))
    conn.execute("DELETE FROM trading_sim_positions")
    conn.execute("DELETE FROM trading_position_peaks")
    conn.execute(
        "UPDATE trading_sim_state SET cash = ?, starting_equity = ?, day_start_equity = ?, day_date = ?, updated_at = ? WHERE id = 1",
        (amt, amt, amt, ts[:10], ts),
    )
    conn.commit()


# --- Daily Target ($100) Profit-Sweep Vault Helpers ---

def record_profit_sweep(
    conn: sqlite3.Connection,
    *,
    mode: str,
    equity_before: float,
    swept_usd: float,
    retained_base_usd: float,
    target_usd: float,
    action: str = "flatten_sweep_pause",
    status: str = "swept",
    note: str = "",
) -> int:
    ensure_tables(conn)
    cur = conn.execute(
        """INSERT INTO trading_profit_sweeps
           (mode, equity_before, swept_usd, retained_base_usd, target_usd, action, status, note, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            str(mode or "sim"),
            round(float(equity_before), 2),
            round(max(0.0, float(swept_usd)), 2),
            round(max(0.0, float(retained_base_usd)), 2),
            round(max(0.0, float(target_usd)), 2),
            str(action or "flatten_sweep_pause"),
            str(status or "swept"),
            str(note or "")[:300],
            _now(),
        ),
    )
    conn.commit()
    return int(cur.lastrowid or 0)


def list_profit_sweeps(
    conn: sqlite3.Connection,
    *,
    mode: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    ensure_tables(conn)
    if mode:
        rows = conn.execute(
            "SELECT * FROM trading_profit_sweeps WHERE mode = ? ORDER BY id DESC LIMIT ?",
            (mode, max(1, int(limit))),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM trading_profit_sweeps ORDER BY id DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
    return [dict(r) for r in rows]


def total_swept_profit(conn: sqlite3.Connection, *, mode: str | None = None) -> float:
    ensure_tables(conn)
    if mode:
        row = conn.execute(
            "SELECT COALESCE(SUM(swept_usd), 0.0) AS tot FROM trading_profit_sweeps WHERE mode = ?",
            (mode,),
        ).fetchone()
    else:
        row = conn.execute("SELECT COALESCE(SUM(swept_usd), 0.0) AS tot FROM trading_profit_sweeps").fetchone()
    return round(float((row["tot"] if row else 0.0) or 0.0), 2)


def target_hit_today(conn: sqlite3.Connection, *, mode: str) -> bool:
    ensure_tables(conn)
    today = _now()[:10]
    row = conn.execute(
        """SELECT COUNT(*) AS cnt FROM trading_profit_sweeps
           WHERE mode = ? AND action IN ('flatten_sweep_pause', 'flatten_withdraw_stop') AND substr(created_at, 1, 10) = ?""",
        (str(mode or "sim"), today),
    ).fetchone()
    return bool(row and int(row["cnt"]) > 0)


def sim_withdraw_to_base(conn: sqlite3.Connection, retain_base_usd: float = 0.0) -> float:
    """Withdraw simulator cash above retain_base_usd (0.0 = pull 100% out!) into the Swept Profit Vault."""
    ensure_tables(conn)
    row = conn.execute("SELECT cash FROM trading_sim_state WHERE id = 1").fetchone()
    cash = float(row["cash"]) if row else 0.0
    base = max(0.0, float(retain_base_usd))
    swept = round(max(0.0, cash - base), 2)
    new_cash = round(min(cash, base), 2)
    ts = _now()
    conn.execute(
        "UPDATE trading_sim_state SET cash = ?, starting_equity = ?, day_start_equity = ?, day_date = ?, updated_at = ? WHERE id = 1",
        (new_cash, new_cash, new_cash, ts[:10], ts),
    )
    conn.commit()
    return swept


# --- Live Cross-Asset Macro & SEC 8-K Intelligence Snapshot ---

def save_macro_state(
    conn: sqlite3.Connection,
    macro: dict[str, Any],
    sec_recent: list[dict[str, Any]] | None = None,
) -> None:
    import json
    ensure_tables(conn)
    ts = _now()
    conn.execute(
        """INSERT INTO trading_macro_state (id, regime, summary, vix, vol_stop_mult, macro_json, sec_8k_json, updated_at)
           VALUES (1, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET
             regime = excluded.regime,
             summary = excluded.summary,
             vix = excluded.vix,
             vol_stop_mult = excluded.vol_stop_mult,
             macro_json = excluded.macro_json,
             sec_8k_json = excluded.sec_8k_json,
             updated_at = excluded.updated_at""",
        (
            str(macro.get("regime") or "BALANCED"),
            str(macro.get("summary") or "")[:240],
            float(macro.get("vix") or 16.0),
            float(macro.get("vol_stop_mult") or 1.0),
            json.dumps(macro or {}),
            json.dumps((sec_recent or [])[:15]),
            ts,
        ),
    )
    conn.commit()


def load_macro_state(conn: sqlite3.Connection) -> dict[str, Any]:
    import json
    ensure_tables(conn)
    row = conn.execute("SELECT * FROM trading_macro_state WHERE id = 1").fetchone()
    if not row:
        return {
            "regime": "BALANCED",
            "summary": "Click Scan Movers & Signals Now to pull live VIX, Oil, 10Y Yield, SEC 8-K & News",
            "vix": 16.0,
            "vol_stop_mult": 1.0,
            "signals": {},
            "sec_recent": [],
            "updated_at": "",
        }
    try:
        macro = json.loads(row["macro_json"] or "{}")
    except Exception:
        macro = {}
    try:
        sec_recent = json.loads(row["sec_8k_json"] or "[]")
    except Exception:
        sec_recent = []
    return {
        "regime": str(row["regime"] or "BALANCED"),
        "summary": str(row["summary"] or ""),
        "vix": float(row["vix"] or 16.0),
        "vol_stop_mult": float(row["vol_stop_mult"] or 1.0),
        "signals": macro.get("signals") or {},
        "sec_recent": sec_recent,
        "updated_at": str(row["updated_at"] or ""),
    }


# --- Closed-Trade Performance Feedback Loop ---

def record_closed_trade(
    conn: sqlite3.Connection,
    *,
    mode: str,
    symbol: str,
    side: str,
    setup_tag: str = "",
    sector: str = "",
    session_bucket: str = "",
    entry_price: float = 0.0,
    exit_price: float = 0.0,
    qty: float = 0.0,
    pnl_usd: float = 0.0,
    pnl_pct: float = 0.0,
    r_multiple: float = 0.0,
    hold_minutes: float = 0.0,
    exit_reason: str = "",
    thesis_text: str = "",
    closed_at: str | None = None,
) -> int:
    ensure_tables(conn)
    cur = conn.execute(
        """INSERT INTO trading_closed_trades
           (mode, symbol, side, setup_tag, sector, session_bucket, entry_price, exit_price,
            qty, pnl_usd, pnl_pct, r_multiple, hold_minutes, exit_reason, thesis_text, closed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            str(mode or "sim").lower(),
            clean_symbol(symbol),
            "short" if str(side or "").lower() == "short" else "long",
            str(setup_tag or "")[:60],
            str(sector or "")[:60],
            str(session_bucket or "")[:24],
            round(float(entry_price or 0.0), 4),
            round(float(exit_price or 0.0), 4),
            round(float(qty or 0.0), 6),
            round(float(pnl_usd or 0.0), 2),
            round(float(pnl_pct or 0.0), 2),
            round(float(r_multiple or 0.0), 2),
            round(max(0.0, float(hold_minutes or 0.0)), 1),
            str(exit_reason or "")[:240],
            str(thesis_text or "")[:400],
            closed_at or _now(),
        ),
    )
    conn.commit()
    return int(cur.lastrowid or 0)


def list_closed_trades(
    conn: sqlite3.Connection,
    *,
    mode: str | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    ensure_tables(conn)
    if mode:
        rows = conn.execute(
            "SELECT * FROM trading_closed_trades WHERE mode = ? ORDER BY id DESC LIMIT ?",
            (str(mode).lower(), max(1, int(limit))),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM trading_closed_trades ORDER BY id DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
    return [dict(r) for r in rows]


def performance_feedback(
    conn: sqlite3.Connection,
    *,
    mode: str | None = None,
    setup_tag: str = "",
    sector: str = "",
    session_bucket: str = "",
) -> dict[str, Any]:
    """Bayesian-shrunk rolling feedback multiplier (0.65x..1.25x) + auto-throttle on bleeding buckets."""
    ensure_tables(conn)
    m_sql = " AND mode = ?" if mode else ""
    m_params: tuple[Any, ...] = (str(mode).lower(),) if mode else ()

    def _query(where: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        rows = conn.execute(
            f"SELECT pnl_usd, r_multiple FROM trading_closed_trades WHERE 1=1{m_sql}{where} ORDER BY id DESC LIMIT 30",
            m_params + params,
        ).fetchall()
        return [dict(r) for r in rows]

    # Prefer the most specific bucket with >= 2 trades, cascading to broader context
    rows: list[dict[str, Any]] = []
    scope = "prior"
    if setup_tag and session_bucket:
        rows = _query(" AND setup_tag = ? AND session_bucket = ?", (setup_tag, session_bucket))
        if len(rows) >= 2:
            scope = f"{setup_tag}/{session_bucket}"
    if len(rows) < 2 and setup_tag and sector:
        rows = _query(" AND setup_tag = ? AND sector = ?", (setup_tag, sector))
        if len(rows) >= 2:
            scope = f"{setup_tag}/{sector}"
    if len(rows) < 2 and setup_tag:
        rows = _query(" AND setup_tag = ?", (setup_tag,))
        if len(rows) >= 2:
            scope = setup_tag
    if len(rows) < 2:
        rows = _query("", ())
        if rows:
            scope = "overall"

    n = len(rows)
    if n == 0:
        return {
            "scope": "prior",
            "trades": 0,
            "win_rate": 0.50,
            "avg_r": 0.20,
            "multiplier": 1.0,
            "throttled": False,
            "throttle_reason": "",
        }

    wins = sum(1 for r in rows if float(r["pnl_usd"] or 0.0) > 0.0)
    raw_wr = wins / n
    raw_r = sum(float(r["r_multiple"] or 0.0) for r in rows) / n

    # Bayesian shrinkage toward neutral prior (n0=4, prior_wr=0.50, prior_r=0.20)
    n0 = 4.0
    smooth_wr = (wins + n0 * 0.50) / (n + n0)
    smooth_r = (sum(float(r["r_multiple"] or 0.0) for r in rows) + n0 * 0.20) / (n + n0)
    mult = max(0.65, min(1.25, 1.0 + (smooth_r - 0.20) * 0.28 + (smooth_wr - 0.50) * 0.40))

    throttled = n >= 6 and raw_wr < 0.25 and raw_r < -0.40
    throttle_reason = (
        f"Feedback auto-throttle on {scope}: {wins}/{n} wins ({raw_wr*100:.0f}%), avg {raw_r:+.2f}R"
        if throttled else ""
    )
    return {
        "scope": scope,
        "trades": n,
        "win_rate": round(raw_wr, 3),
        "avg_r": round(raw_r, 2),
        "multiplier": round(mult, 2),
        "throttled": throttled,
        "throttle_reason": throttle_reason,
    }


def performance_summary(conn: sqlite3.Connection, *, mode: str | None = None) -> dict[str, Any]:
    """Aggregate closed-trade statistics and per-setup/session breakdown for the Trading UI & companion."""
    ensure_tables(conn)
    trades = list_closed_trades(conn, mode=mode, limit=200)
    total = len(trades)
    if total == 0:
        return {
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate_pct": 0.0,
            "avg_r": 0.0,
            "total_pnl_usd": 0.0,
            "avg_hold_minutes": 0.0,
            "by_bucket": [],
        }
    wins = sum(1 for t in trades if float(t["pnl_usd"] or 0.0) > 0.0)
    losses = total - wins
    tot_pnl = round(sum(float(t["pnl_usd"] or 0.0) for t in trades), 2)
    avg_r = round(sum(float(t["r_multiple"] or 0.0) for t in trades) / total, 2)
    avg_hold = round(sum(float(t["hold_minutes"] or 0.0) for t in trades) / total, 1)

    buckets: dict[str, dict[str, Any]] = {}
    for t in trades:
        key = f"{t.get('setup_tag') or 'general'} / {t.get('session_bucket') or 'session'}"
        b = buckets.setdefault(key, {"bucket": key, "trades": 0, "wins": 0, "r_sum": 0.0, "pnl": 0.0})
        b["trades"] += 1
        if float(t["pnl_usd"] or 0.0) > 0.0:
            b["wins"] += 1
        b["r_sum"] += float(t["r_multiple"] or 0.0)
        b["pnl"] += float(t["pnl_usd"] or 0.0)

    by_bucket: list[dict[str, Any]] = []
    for b in buckets.values():
        n = b["trades"]
        wr = b["wins"] / n
        ar = b["r_sum"] / n
        throttled = n >= 6 and wr < 0.25 and ar < -0.40
        by_bucket.append({
            "bucket": b["bucket"],
            "trades": n,
            "win_rate_pct": round(wr * 100.0, 1),
            "avg_r": round(ar, 2),
            "pnl_usd": round(b["pnl"], 2),
            "throttled": throttled,
        })
    by_bucket.sort(key=lambda x: (-x["trades"], -x["avg_r"]))
    return {
        "total_trades": total,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": round((wins / total) * 100.0, 1),
        "avg_r": avg_r,
        "total_pnl_usd": tot_pnl,
        "avg_hold_minutes": avg_hold,
        "by_bucket": by_bucket[:10],
    }


# =====================================================================
# ISOLATED SINGLE-DAY INTRADAY SPRINTER SLEEVE ($1 -> $100)
# =====================================================================

def get_or_create_sprinter_session(
    conn: sqlite3.Connection,
    *,
    mode: str,
    starting_equity: float = 1.0,
    target_usd: float | None = None,
    session_date: str | None = None,
) -> dict[str, Any]:
    """Load or initialize today's isolated intraday sprinter sleeve."""
    day = (session_date or _now()[:10]).strip()
    row = conn.execute(
        "SELECT * FROM trading_sprinter_sessions WHERE session_date = ? AND mode = ?",
        (day, mode),
    ).fetchone()
    if not row:
        ts = _now()
        conn.execute(
            """INSERT INTO trading_sprinter_sessions
               (session_date, mode, starting_equity, realized_pl, sprinter_symbols_json,
                locked, locked_reason, locked_at, updated_at)
               VALUES (?, ?, ?, 0.0, '[]', 0, '', '', ?)""",
            (day, mode, max(1.0, float(starting_equity or 1.0)), ts),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM trading_sprinter_sessions WHERE session_date = ? AND mode = ?",
            (day, mode),
        ).fetchone()
    item = dict(row)
    try:
        item["sprinter_symbols"] = list(json.loads(item.get("sprinter_symbols_json") or "[]"))
    except ValueError:
        item["sprinter_symbols"] = []
    return item


def register_sprinter_symbol(
    conn: sqlite3.Connection,
    *,
    mode: str,
    symbol: str,
    session_date: str | None = None,
) -> list[str]:
    sess = get_or_create_sprinter_session(conn, mode=mode, session_date=session_date)
    sym = clean_symbol(symbol)
    syms = list(sess["sprinter_symbols"])
    if sym and sym not in syms:
        syms.append(sym)
    conn.execute(
        "UPDATE trading_sprinter_sessions SET sprinter_symbols_json = ?, updated_at = ? WHERE session_date = ? AND mode = ?",
        (json.dumps(syms), _now(), sess["session_date"], mode),
    )
    conn.commit()
    return syms


def unregister_sprinter_symbol(
    conn: sqlite3.Connection,
    *,
    mode: str,
    symbol: str,
    session_date: str | None = None,
) -> list[str]:
    sess = get_or_create_sprinter_session(conn, mode=mode, session_date=session_date)
    sym = clean_symbol(symbol)
    syms = [s for s in sess["sprinter_symbols"] if s != sym]
    conn.execute(
        "UPDATE trading_sprinter_sessions SET sprinter_symbols_json = ?, updated_at = ? WHERE session_date = ? AND mode = ?",
        (json.dumps(syms), _now(), sess["session_date"], mode),
    )
    conn.commit()
    return syms


def record_sprinter_realized_pl(
    conn: sqlite3.Connection,
    *,
    mode: str,
    delta_usd: float,
    session_date: str | None = None,
) -> dict[str, Any]:
    sess = get_or_create_sprinter_session(conn, mode=mode, session_date=session_date)
    new_pl = round(float(sess["realized_pl"] or 0.0) + float(delta_usd or 0.0), 4)
    conn.execute(
        "UPDATE trading_sprinter_sessions SET realized_pl = ?, updated_at = ? WHERE session_date = ? AND mode = ?",
        (new_pl, _now(), sess["session_date"], mode),
    )
    conn.commit()
    return get_or_create_sprinter_session(conn, mode=mode, session_date=sess["session_date"])


def lock_sprinter_session(
    conn: sqlite3.Connection,
    *,
    mode: str,
    reason: str,
    session_date: str | None = None,
) -> dict[str, Any]:
    sess = get_or_create_sprinter_session(conn, mode=mode, session_date=session_date)
    ts = _now()
    conn.execute(
        """UPDATE trading_sprinter_sessions
           SET locked = 1, locked_reason = ?, locked_at = ?, sprinter_symbols_json = '[]', updated_at = ?
           WHERE session_date = ? AND mode = ?""",
        (reason[:240], ts, ts, sess["session_date"], mode),
    )
    conn.commit()
    return get_or_create_sprinter_session(conn, mode=mode, session_date=sess["session_date"])


def is_sprinter_locked_today(
    conn: sqlite3.Connection,
    *,
    mode: str,
    session_date: str | None = None,
) -> tuple[bool, str]:
    day = (session_date or _now()[:10]).strip()
    row = conn.execute(
        "SELECT locked, locked_reason FROM trading_sprinter_sessions WHERE session_date = ? AND mode = ?",
        (day, mode),
    ).fetchone()
    if row and int(row["locked"] or 0) == 1:
        return True, str(row["locked_reason"] or "Sprinter session locked for today.")
    return False, ""


# =====================================================================
# PRE-MARKET CATALYST CACHE (08:00-09:29 ET)
# =====================================================================

def save_premarket_cache(
    conn: sqlite3.Connection,
    rows: list[dict[str, Any]],
    *,
    session_date: str | None = None,
) -> int:
    day = (session_date or _now()[:10]).strip()
    ts = _now()
    conn.execute("DELETE FROM trading_premarket_cache WHERE session_date = ?", (day,))
    count = 0
    for r in rows:
        sym = clean_symbol(str(r.get("symbol") or ""))
        if not sym:
            continue
        conn.execute(
            """INSERT OR REPLACE INTO trading_premarket_cache
               (session_date, symbol, label, price, change_pct, vol_accel, spread_pct,
                days_to_cover, causal_bias, catalyst_summary, rank_score, source, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                day,
                sym,
                str(r.get("label") or "")[:120],
                float(r.get("price") or 0.0),
                float(r.get("change_pct") or 0.0),
                float(r.get("vol_accel") or 1.0),
                float(r.get("spread_pct") or 0.05),
                float(r.get("days_to_cover") or 0.0),
                int(r.get("causal_bias") or 0),
                str(r.get("catalyst_summary") or "")[:300],
                float(r.get("rank_score") or 0.0),
                str(r.get("source") or "")[:60],
                ts,
            ),
        )
        count += 1
    conn.commit()
    return count


def load_premarket_cache(
    conn: sqlite3.Connection,
    *,
    session_date: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    day = (session_date or _now()[:10]).strip()
    rows = conn.execute(
        "SELECT * FROM trading_premarket_cache WHERE session_date = ? ORDER BY rank_score DESC LIMIT ?",
        (day, max(1, min(50, int(limit)))),
    ).fetchall()
    return [dict(r) for r in rows]


# =====================================================================
# AUSTRIAN CAUSAL GRAPH PERSISTENCE (Event X -> Group Y -> Company Z)
# =====================================================================

def upsert_causal_event(conn: sqlite3.Connection, event: dict[str, Any]) -> None:
    ts = _now()
    conn.execute(
        """INSERT INTO trading_causal_events
           (event_key, event_type, headline, source, polarity, urgency,
            demographic_group, mechanism, immediacy, raw_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(event_key) DO UPDATE SET
             event_type = excluded.event_type,
             headline = excluded.headline,
             polarity = excluded.polarity,
             urgency = excluded.urgency,
             demographic_group = excluded.demographic_group,
             mechanism = excluded.mechanism,
             immediacy = excluded.immediacy,
             raw_json = excluded.raw_json""",
        (
            str(event["event_key"]),
            str(event.get("event_type") or "macro")[:40],
            str(event.get("headline") or "")[:320],
            str(event.get("source") or "")[:80],
            int(event.get("polarity") or 0),
            str(event.get("urgency") or "intraday")[:30],
            str(event.get("demographic_group") or "")[:160],
            str(event.get("mechanism") or "")[:320],
            str(event.get("immediacy") or "intraday")[:30],
            json.dumps(event.get("raw") or {}),
            ts,
        ),
    )
    conn.commit()


def upsert_causal_edge(conn: sqlite3.Connection, edge: dict[str, Any]) -> None:
    sym = clean_symbol(str(edge.get("ticker_z") or ""))
    if not sym:
        return
    ts = _now()
    conn.execute(
        """INSERT INTO trading_causal_edges
           (event_key, demographic_y, ticker_z, direction, exposure_weight,
            causal_bias_score, rationale, expires_at, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(event_key, ticker_z) DO UPDATE SET
             demographic_y = excluded.demographic_y,
             direction = excluded.direction,
             exposure_weight = excluded.exposure_weight,
             causal_bias_score = excluded.causal_bias_score,
             rationale = excluded.rationale,
             expires_at = excluded.expires_at""",
        (
            str(edge["event_key"]),
            str(edge.get("demographic_y") or "")[:160],
            sym,
            1 if int(edge.get("direction") or 1) >= 0 else -1,
            float(edge.get("exposure_weight") or 1.0),
            max(-100, min(100, int(edge.get("causal_bias_score") or 0))),
            str(edge.get("rationale") or "")[:320],
            str(edge.get("expires_at") or ""),
            ts,
        ),
    )
    conn.commit()


def query_causal_edges_for_symbol(
    conn: sqlite3.Connection,
    symbol: str,
    *,
    now_iso: str | None = None,
) -> list[dict[str, Any]]:
    sym = clean_symbol(symbol)
    if not sym:
        return []
    now_s = now_iso or _now()
    rows = conn.execute(
        """SELECT e.*, ev.event_type, ev.headline, ev.source, ev.mechanism, ev.immediacy
           FROM trading_causal_edges e
           LEFT JOIN trading_causal_events ev ON ev.event_key = e.event_key
           WHERE e.ticker_z = ? AND (e.expires_at = '' OR e.expires_at >= ?)
           ORDER BY ABS(e.causal_bias_score) DESC, e.created_at DESC
           LIMIT 12""",
        (sym, now_s),
    ).fetchall()
    return [dict(r) for r in rows]


def list_active_causal_events(
    conn: sqlite3.Connection,
    *,
    limit: int = 25,
    now_iso: str | None = None,
) -> list[dict[str, Any]]:
    now_s = now_iso or _now()
    rows = conn.execute(
        """SELECT ev.*, COUNT(e.id) AS edge_count,
                  GROUP_CONCAT(e.ticker_z || ':' || e.causal_bias_score, ', ') AS exposed_tickers
           FROM trading_causal_events ev
           LEFT JOIN trading_causal_edges e
             ON e.event_key = ev.event_key AND (e.expires_at = '' OR e.expires_at >= ?)
           GROUP BY ev.event_key
           ORDER BY ev.created_at DESC
           LIMIT ?""",
        (now_s, max(1, min(100, int(limit)))),
    ).fetchall()
    return [dict(r) for r in rows]


def list_top_causal_biases(
    conn: sqlite3.Connection,
    *,
    limit: int = 20,
    now_iso: str | None = None,
) -> list[dict[str, Any]]:
    now_s = now_iso or _now()
    rows = conn.execute(
        """SELECT ticker_z AS symbol,
                  MAX(demographic_y) AS demographic_y,
                  SUM(causal_bias_score) AS raw_score,
                  COUNT(*) AS event_count,
                  MAX(rationale) AS top_rationale
           FROM trading_causal_edges
           WHERE expires_at = '' OR expires_at >= ?
           GROUP BY ticker_z
           ORDER BY ABS(SUM(causal_bias_score)) DESC
           LIMIT ?""",
        (now_s, max(1, min(50, int(limit)))),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["causal_bias_score"] = max(-100, min(100, int(item.get("raw_score") or 0)))
        out.append(item)
    return out
