"""A/B harness (Phase 4): memory trader vs control from NOFX's own SQLite.

Usage:  python -m abtest.compare --memory t2-memory --control t1-control
Reads read-only; prints realized return, win rate, max drawdown,
risk-adjusted return (return / maxDD), and decision-distribution drift.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter

from memlib.config import load_config
from sidecar.watcher import open_nofx_ro


def trade_stats(conn, trader_id: str) -> dict:
    rows = conn.execute(
        "SELECT realized_pnl, fee FROM trader_positions "
        "WHERE trader_id=? AND status='CLOSED'", (trader_id,)).fetchall()
    pnls = [r["realized_pnl"] for r in rows]
    wins = sum(1 for p in pnls if p > 0)
    return {
        "closed_trades": len(pnls),
        "realized_pnl": round(sum(pnls), 4),
        "fees": round(sum(r["fee"] for r in rows), 4),
        "win_rate": round(wins / len(pnls), 3) if pnls else None,
    }


def equity_stats(conn, trader_id: str) -> dict:
    rows = conn.execute(
        "SELECT total_equity FROM trader_equity_snapshots "
        "WHERE trader_id=? ORDER BY timestamp ASC", (trader_id,)).fetchall()
    eq = [r["total_equity"] for r in rows if r["total_equity"] > 0]
    if len(eq) < 2:
        return {"return_pct": None, "max_drawdown_pct": None, "risk_adjusted": None}
    ret = (eq[-1] - eq[0]) / eq[0] * 100
    peak, max_dd = eq[0], 0.0
    for v in eq:
        peak = max(peak, v)
        max_dd = max(max_dd, (peak - v) / peak * 100)
    return {
        "return_pct": round(ret, 3),
        "max_drawdown_pct": round(max_dd, 3),
        "risk_adjusted": round(ret / max_dd, 3) if max_dd > 0 else None,
    }


def decision_distribution(conn, trader_id: str) -> dict:
    """Action mix + symbol concentration — the poisoning tell is a sudden shift
    here right after a lesson update (plan §3 Phase 4)."""
    rows = conn.execute(
        "SELECT decisions FROM decision_records WHERE trader_id=? "
        "ORDER BY id DESC LIMIT 200", (trader_id,)).fetchall()
    actions, symbols = Counter(), Counter()
    for r in rows:
        try:
            decisions = json.loads(r["decisions"] or "[]")
        except (json.JSONDecodeError, TypeError):
            continue
        for d in decisions:
            if not isinstance(d, dict):
                continue
            actions[d.get("action", "?")] += 1
            if d.get("symbol"):
                symbols[d["symbol"]] += 1
    total = sum(symbols.values()) or 1
    return {
        "actions": dict(actions),
        "top_symbol_share": round(symbols.most_common(1)[0][1] / total, 3) if symbols else None,
        "symbols": dict(symbols.most_common(5)),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--memory", required=True, help="trader_id of the memory trader")
    ap.add_argument("--control", required=True, help="trader_id of the control trader")
    args = ap.parse_args()

    cfg = load_config()
    conn = open_nofx_ro(cfg["sidecar"]["nofx_db"])
    report = {}
    for label, tid in [("memory", args.memory), ("control", args.control)]:
        report[label] = {"trader_id": tid, **trade_stats(conn, tid),
                         **equity_stats(conn, tid),
                         "decisions": decision_distribution(conn, tid)}
    conn.close()

    print(json.dumps(report, indent=2))
    m, c = report["memory"], report["control"]
    if m["risk_adjusted"] is not None and c["risk_adjusted"] is not None:
        verdict = "MEMORY LEADS" if m["risk_adjusted"] > c["risk_adjusted"] else "CONTROL LEADS"
        print(f"\n{verdict}: risk-adjusted {m['risk_adjusted']} vs {c['risk_adjusted']}")


if __name__ == "__main__":
    main()
