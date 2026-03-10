"""
logger.py — SQLite trade log
Schema: timestamp, signal_summary, llm_reasoning, symbol, side, qty, price, outcome, pnl
"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).parent / "trades.db"


def init_db(db_path: Path = DB_PATH):
    """Create trades table if it doesn't exist."""
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS trades (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp   TEXT NOT NULL,
            symbol      TEXT NOT NULL,
            side        TEXT NOT NULL,          -- "buy" | "sell"
            qty         REAL NOT NULL,
            price       REAL,                   -- fill price (null if pending)
            order_id    TEXT,
            signal_json TEXT,                   -- JSON blob of all signals
            reasoning   TEXT,                   -- LLM reasoning text
            outcome     TEXT DEFAULT 'open',    -- "open" | "closed" | "cancelled"
            pnl         REAL,                   -- realized P&L when closed
            notes       TEXT
        )
    """)
    conn.commit()
    conn.close()


def log_trade(
    symbol: str,
    side: str,
    qty: float,
    price: float | None,
    signal: dict,
    reasoning: str,
    order_id: str | None = None,
    db_path: Path = DB_PATH,
) -> int:
    """
    Insert a new trade record. Returns the row id.
    """
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    cur = conn.execute(
        """
        INSERT INTO trades (timestamp, symbol, side, qty, price, order_id, signal_json, reasoning)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            datetime.now(timezone.utc).isoformat(),
            symbol, side, qty, price,
            order_id,
            json.dumps(signal, default=str),
            reasoning,
        ),
    )
    row_id = cur.lastrowid
    conn.commit()
    conn.close()
    return row_id


def update_outcome(row_id: int, outcome: str, pnl: float | None = None, db_path: Path = DB_PATH):
    """Update trade outcome and P&L after close."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE trades SET outcome=?, pnl=? WHERE id=?",
        (outcome, pnl, row_id),
    )
    conn.commit()
    conn.close()


def get_today_trades(db_path: Path = DB_PATH) -> list[dict]:
    """Return today's trades as list of dicts."""
    init_db(db_path)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM trades WHERE timestamp LIKE ? ORDER BY timestamp DESC",
        (f"{today}%",),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_all_trades(limit: int = 100, db_path: Path = DB_PATH) -> list[dict]:
    """Return recent trades as list of dicts."""
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM trades ORDER BY timestamp DESC LIMIT ?",
        (limit,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_summary(db_path: Path = DB_PATH) -> dict:
    """Return P&L summary stats."""
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    row = conn.execute("""
        SELECT
            COUNT(*) as total_trades,
            SUM(CASE WHEN outcome='closed' THEN 1 ELSE 0 END) as closed,
            SUM(CASE WHEN outcome='open' THEN 1 ELSE 0 END) as open_trades,
            ROUND(SUM(COALESCE(pnl, 0)), 2) as total_pnl,
            ROUND(AVG(CASE WHEN pnl IS NOT NULL THEN pnl END), 2) as avg_pnl
        FROM trades
    """).fetchone()
    conn.close()
    return dict(row) if row else {}


if __name__ == "__main__":
    import json
    summary = get_summary()
    print(f"Trade summary: {json.dumps(summary, indent=2)}")
    trades = get_today_trades()
    print(f"Today's trades: {len(trades)}")
    for t in trades:
        print(f"  {t['timestamp'][:19]} {t['side']:4} {t['qty']}x {t['symbol']} @ {t['price']} [{t['outcome']}]")
