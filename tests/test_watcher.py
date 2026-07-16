"""Watcher resilience: a single malformed row must not stall the whole poll
loop (the high-water mark would otherwise retry it forever)."""

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from sidecar.watcher import Watcher

DDL = """
CREATE TABLE decision_records(
  id INTEGER PRIMARY KEY AUTOINCREMENT, trader_id TEXT, timestamp DATETIME,
  cot_trace TEXT, decisions TEXT, success BOOLEAN, error_message TEXT);
CREATE TABLE trader_positions(
  id INTEGER PRIMARY KEY, trader_id TEXT, symbol TEXT, side TEXT, entry_price REAL,
  exit_price REAL, entry_time INTEGER, exit_time INTEGER, realized_pnl REAL,
  leverage INTEGER, status TEXT, close_reason TEXT, quantity REAL);
"""


@pytest.fixture
def cfg(tmp_path):
    db = tmp_path / "nofx.db"
    conn = sqlite3.connect(db)
    conn.executescript(DDL)
    # one good decision, one with malformed JSON, one good — the bad one in the
    # middle must not prevent the third from being logged.
    conn.executemany(
        "INSERT INTO decision_records(trader_id,timestamp,cot_trace,decisions,success,error_message)"
        " VALUES (?,?,?,?,?,?)",
        [("t", "2026-07-15", "", '[{"action":"hold"}]', 1, None),
         ("t", "2026-07-15", "", "NOT JSON AT ALL", 1, None),
         ("t", "2026-07-15", "", None, 1, None)])
    # a closed position with entry_price=0 (pnl div-by-zero guard) must not crash
    conn.execute(
        "INSERT INTO trader_positions VALUES (1,'t','BTC','long',0,0,1000,2000,1.0,2,'CLOSED','tp',0.01)")
    conn.commit()
    conn.close()
    return {"vault": {"path": str(tmp_path / "vault")},
            "sidecar": {"nofx_db": str(db), "state_db": str(tmp_path / "state.db")},
            "proxy": {"reasoning_dir": str(tmp_path / "logs" / "reasoning")}}


def test_malformed_row_does_not_stall(cfg):
    w = Watcher(cfg)
    stats = w.poll_once()          # must not raise
    assert stats["decisions"] == 3  # all three advanced past, including the bad one
    assert stats["trades"] == 1     # entry_price=0 position handled
    # idempotent: high-water mark advanced past every row
    assert w.poll_once() == {"trades": 0, "decisions": 0}
    log_lines = (Path(cfg["proxy"]["reasoning_dir"]).parent / "decisions.jsonl").read_text().splitlines()
    assert len(log_lines) == 3      # the malformed row is preserved, not dropped
