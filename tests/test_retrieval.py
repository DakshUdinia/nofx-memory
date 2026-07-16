"""Retrieval unit tests: determinism, token budget, priority order, scoping."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from memlib.tokens import estimate_tokens
from memlib.vault import Note, Vault
from sidecar.retrieval import Retriever, parse_symbols

CFG = {"memory": {"token_budget": 700, "recent_trades_per_symbol": 5,
                  "min_confidence_active": 3, "max_active_lessons": 40, "decay_weeks": 3}}


@pytest.fixture
def vault(tmp_path):
    v = Vault(tmp_path)
    Note(path=tmp_path / "regimes" / "2026-W29.md",
         meta={"tags": ["regime"], "week": "2026-W29", "regime": "ranging"},
         body="Ranging week, low volatility.").save()
    Note(path=tmp_path / "lessons" / "active-one.md",
         meta={"tags": ["lesson"], "scope": ["all"], "confidence": 4, "status": "active"},
         body="Confirmed rule about chop.").save()
    Note(path=tmp_path / "lessons" / "btc-only.md",
         meta={"tags": ["lesson"], "scope": ["BTC"], "confidence": 3, "status": "active"},
         body="BTC-scoped rule.").save()
    Note(path=tmp_path / "lessons" / "probation-one.md",
         meta={"tags": ["lesson"], "scope": ["all"], "confidence": 1, "status": "probation"},
         body="Unconfirmed rule.").save()
    Note(path=tmp_path / "lessons" / "archived-one.md",
         meta={"tags": ["lesson"], "scope": ["all"], "confidence": 0, "status": "archived"},
         body="Dead rule that must never appear.").save()
    Note(path=tmp_path / "trades" / "BTC" / "2026-07-15-1.md",
         meta={"symbol": "BTC", "direction": "long", "closed": "2026-07-15T10:00:00+00:00",
               "pnl_pct": 1.5, "leverage": 3, "outcome": "win", "close_reason": "take_profit"},
         body="won").save()
    return v


PROMPT = "Market data for BTCUSDT: price 64000, EMA20 ..., RSI 55. Account equity 120 USDC."


def test_parse_symbols():
    assert parse_symbols(PROMPT) == ["BTC"]
    assert parse_symbols("ETH/USDT and SOL-USDC pumping") == ["ETH", "SOL"]
    assert parse_symbols("nothing here") == []
    assert parse_symbols("ignored", explicit=["btcusdt"]) == ["BTC"]


def test_deterministic(vault):
    r = Retriever(vault, CFG)
    assert r.memory_block(PROMPT) == r.memory_block(PROMPT)


def test_priority_order_and_content(vault):
    block = Retriever(vault, CFG).memory_block(PROMPT)
    assert block.index("Market regime") < block.index("Lessons (confirmed)")
    assert block.index("Lessons (confirmed)") < block.index("Recent BTC trades")
    assert block.index("Recent BTC trades") < block.index("unconfirmed")
    assert "advisory" in block
    assert "Dead rule" not in block          # archived never injected
    assert "BTC-scoped rule" in block        # scope match
    assert "[UNCONFIRMED]" in block          # probation flagged


def test_scope_filtering(vault):
    block = Retriever(vault, CFG).memory_block("Market data for ETHUSDT only")
    assert "BTC-scoped rule" not in block
    assert "Confirmed rule" in block          # scope: all still applies


def test_token_budget(vault):
    # long regime body + trades + many lessons: the full section mix that used
    # to leak over budget when accounting was done with per-line estimates.
    Note(path=vault.root / "regimes" / "2026-W29.md",
         meta={"week": "2026-W29"}, body="Volatile chop week. " * 60).save()
    for i in range(60):
        Note(path=vault.root / "lessons" / f"filler-{i:02d}.md",
             meta={"tags": ["lesson"], "scope": ["all"], "confidence": 3, "status": "active"},
             body="Filler lesson body with enough words to consume budget " * 8).save()
    for i in range(30):
        Note(path=vault.root / "trades" / "BTC" / f"2026-07-{i % 28 + 1:02d}-{i}.md",
             meta={"symbol": "BTC", "direction": "long", "leverage": 3, "outcome": "win",
                   "pnl_pct": 1.1, "closed": f"2026-07-{i % 28 + 1:02d}T00:00:00+00:00"},
             body="t").save()
    for budget in (50, 100, 200, 400, 700, 1000):
        cfg = {"memory": {**CFG["memory"], "token_budget": budget}}
        block = Retriever(vault, cfg).memory_block(PROMPT)
        assert estimate_tokens(block) <= budget, f"over budget at {budget}"


def test_recent_trades_order_and_scale(tmp_path):
    """recent_trades returns the exact most-recent N by close time, parsing only
    a small tail (not every note) so retrieval stays fast as the vault grows."""
    v = Vault(tmp_path)
    recs = []
    for i in range(300):
        day = f"2026-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}"
        ts = f"{day}T{(i * 7) % 24:02d}:{(i * 13) % 60:02d}:00+00:00"
        Note(path=tmp_path / "trades" / "BTC" / f"{day}-{i}.md",
             meta={"symbol": "BTC", "closed": ts, "position_id": i}, body="x").save()
        recs.append((ts, i))
    want = [i for _, i in sorted(recs, reverse=True)[:5]]
    got = [n.meta["position_id"] for n in v.recent_trades("BTC", 5)]
    assert got == want


def test_missing_symbol_trades_dir(tmp_path):
    assert Vault(tmp_path).recent_trades("BTC", 5) == []


def test_empty_vault(tmp_path):
    assert Retriever(Vault(tmp_path), CFG).memory_block(PROMPT) == ""
