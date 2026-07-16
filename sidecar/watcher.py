"""NOFX SQLite watcher: read-only polling, note generation, raw decision log.

Hard rules (plan §2.3): open NOFX's DB with mode=ro — never write to it; track
high-water marks in the sidecar's own SQLite file.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from memlib.vault import Note, Vault

log = logging.getLogger("sidecar.watcher")

CONSUMED = {
    "decision_records": {"id", "trader_id", "timestamp", "cot_trace", "decisions",
                         "input_prompt", "success", "error_message"},
    "trader_positions": {"id", "trader_id", "symbol", "side", "entry_price", "exit_price",
                         "entry_time", "exit_time", "realized_pnl", "leverage", "status",
                         "close_reason", "quantity"},
    "trader_equity_snapshots": {"id", "trader_id", "timestamp", "total_equity"},
}


def open_nofx_ro(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0,
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def check_schema(conn: sqlite3.Connection) -> None:
    """Fail loudly on NOFX schema drift (plan risk register)."""
    for table, cols in CONSUMED.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        missing = cols - have
        if missing:
            raise RuntimeError(
                f"NOFX schema drift: table {table!r} missing columns {sorted(missing)} "
                f"— NOFX was updated; re-run recon (docs/nofx-sqlite-schema.md)")


class Watcher:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.vault = Vault(cfg["vault"]["path"])
        self.state_path = Path(cfg["sidecar"]["state_db"])
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.raw_log = Path(cfg["proxy"]["reasoning_dir"]).parent / "decisions.jsonl"
        self._stop = threading.Event()

    # ---- sidecar-owned state ----

    def _state(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.state_path, check_same_thread=False)
        conn.execute("CREATE TABLE IF NOT EXISTS highwater (key TEXT PRIMARY KEY, value INTEGER)")
        return conn

    def _get_hw(self, conn, key: str) -> int:
        row = conn.execute("SELECT value FROM highwater WHERE key=?", (key,)).fetchone()
        return row[0] if row else 0

    def _set_hw(self, conn, key: str, value: int) -> None:
        conn.execute("INSERT INTO highwater(key,value) VALUES(?,?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        conn.commit()

    # ---- note generation ----

    def _write_trade_note(self, row: sqlite3.Row) -> None:
        closed = datetime.fromtimestamp(row["exit_time"] / 1000, tz=timezone.utc)
        opened = datetime.fromtimestamp(row["entry_time"] / 1000, tz=timezone.utc)
        entry, exit_ = row["entry_price"], row["exit_price"]
        direction = "long" if row["side"].lower() in ("long", "buy") else "short"
        sign = 1 if direction == "long" else -1
        pnl_pct = (sign * (exit_ - entry) / entry * 100) if entry else 0.0
        note = Note(
            path=self.vault.trade_note_path(row["symbol"], closed, row["id"]),
            meta={
                "symbol": row["symbol"],
                "direction": direction,
                "opened": opened.isoformat(),
                "closed": closed.isoformat(),
                "entry": entry,
                "exit": exit_,
                "pnl_pct": round(pnl_pct, 2),
                "realized_pnl": row["realized_pnl"],
                "leverage": row["leverage"],
                "close_reason": row["close_reason"],
                "setup": "unclassified",  # reflection job classifies
                "regime": "unknown",
                "trader_id": row["trader_id"],
                "outcome": "win" if row["realized_pnl"] > 0 else "loss",
                "position_id": row["id"],
            },
            body=(f"{direction} {row['symbol']} {row['quantity']} @ {entry} -> {exit_} "
                  f"({row['close_reason'] or 'closed'}). Auto-generated from NOFX position "
                  f"{row['id']}; postmortem pending."),
        )
        note.save()
        self._append_daily(note)

    def _append_daily(self, trade: Note) -> None:
        day = datetime.fromisoformat(trade.meta["closed"]).date()
        path = self.vault.daily_path(day)
        line = (f"- {trade.meta['symbol']} {trade.meta['direction']} "
                f"{trade.meta['pnl_pct']:+.2f}% ({trade.meta['outcome']}) "
                f"[[{trade.path.stem}]] trader={trade.meta['trader_id']}\n")
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"---\ntags: [daily]\ndate: {day.isoformat()}\n---\n\n"
                            f"# {day.isoformat()} — closed trades\n\n")
        path.write_text(path.read_text() + line)

    def _log_decision(self, row: sqlite3.Row) -> None:
        self.raw_log.parent.mkdir(parents=True, exist_ok=True)
        try:
            decisions = json.loads(row["decisions"] or "[]")
        except (json.JSONDecodeError, TypeError):
            # NOFX writes this column; a malformed/torn value must not stall the
            # whole decision pipeline. Preserve the raw text for forensics.
            log.warning("decision %s: unparseable decisions JSON, logging raw", row["id"])
            decisions = {"_unparsed": row["decisions"]}
        rec = {
            "decision_id": row["id"],
            "trader_id": row["trader_id"],
            "timestamp": str(row["timestamp"]),
            "success": bool(row["success"]),
            "error": row["error_message"],
            "decisions": decisions,
            "cot_trace": row["cot_trace"],  # empty when proxy strips; proxy log fills the gap
        }
        with open(self.raw_log, "a") as f:
            f.write(json.dumps(rec) + "\n")

    # ---- poll loop ----

    def poll_once(self) -> dict:
        nofx = open_nofx_ro(self.cfg["sidecar"]["nofx_db"])
        try:
            state = self._state()
            stats = {"trades": 0, "decisions": 0}

            hw = self._get_hw(state, "position_exit_time")
            rows = nofx.execute(
                "SELECT * FROM trader_positions WHERE status='CLOSED' AND exit_time > ? "
                "ORDER BY exit_time ASC LIMIT 200", (hw,)).fetchall()
            for row in rows:
                try:
                    self._write_trade_note(row)
                except Exception:
                    # one malformed position must not stall every later trade;
                    # advance past it (hw is monotonic in exit_time) and alert.
                    log.exception("skipping position %s (exit_time=%s)",
                                  row["id"], row["exit_time"])
                self._set_hw(state, "position_exit_time", row["exit_time"])
                stats["trades"] += 1

            hw = self._get_hw(state, "decision_id")
            rows = nofx.execute(
                "SELECT * FROM decision_records WHERE id > ? ORDER BY id ASC LIMIT 500",
                (hw,)).fetchall()
            for row in rows:
                try:
                    self._log_decision(row)
                except Exception:
                    log.exception("skipping decision %s", row["id"])
                self._set_hw(state, "decision_id", row["id"])
                stats["decisions"] += 1

            state.close()
            return stats
        finally:
            nofx.close()

    def run_forever(self):
        interval = int(self.cfg["sidecar"]["poll_seconds"])
        # schema check once at startup; DB may not exist until NOFX first runs
        while not self._stop.is_set():
            try:
                conn = open_nofx_ro(self.cfg["sidecar"]["nofx_db"])
                check_schema(conn)
                conn.close()
                break
            except (sqlite3.OperationalError, RuntimeError) as e:
                log.warning("NOFX DB not ready (%s); retrying in %ss", e, interval)
                self._stop.wait(interval)
        while not self._stop.is_set():
            try:
                stats = self.poll_once()
                if stats["trades"] or stats["decisions"]:
                    log.info("watcher: %s", stats)
            except Exception:
                log.exception("watcher poll failed")
            self._stop.wait(interval)

    def stop(self):
        self._stop.set()
