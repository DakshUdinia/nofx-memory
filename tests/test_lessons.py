"""Lesson lifecycle tests: confirm/contradict transitions, decay, cap."""

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from memlib.vault import Note, Vault, parse_note
from reflection.reflect import apply_decay_and_cap, apply_update

CFG = {"memory": {"token_budget": 700, "recent_trades_per_symbol": 5,
                  "min_confidence_active": 3, "max_active_lessons": 3, "decay_weeks": 3}}
TODAY = date(2026, 7, 16)


@pytest.fixture
def vault(tmp_path):
    return Vault(tmp_path)


def lesson(vault, slug, conf, status, last="2026-07-14"):
    n = Note(path=vault.root / "lessons" / f"{slug}.md",
             meta={"tags": ["lesson"], "scope": ["all"], "confidence": conf,
                   "last_confirmed": last, "status": status},
             body=f"rule {slug}")
    n.save()
    return n


def test_new_lesson_starts_probation(vault):
    msg = apply_update(vault, {"op": "new", "slug": "fresh_rule", "scope": ["all"],
                               "setup": "x", "rule": "A rule."}, TODAY)
    assert "probation" in msg
    n = parse_note(vault.root / "lessons" / "fresh-rule.md")
    assert n.meta["confidence"] == 1 and n.meta["status"] == "probation"


def test_confirm_promotes_at_threshold(vault):
    lesson(vault, "almost", 2, "probation")
    apply_update(vault, {"op": "confirm", "slug": "almost", "evidence": "worked"}, TODAY)
    n = parse_note(vault.root / "lessons" / "almost.md")
    assert n.meta["confidence"] == 3 and n.meta["status"] == "active"
    assert n.meta["last_confirmed"] == TODAY.isoformat()


def test_contradict_archives_at_zero(vault):
    lesson(vault, "shaky", 1, "probation")
    apply_update(vault, {"op": "contradict", "slug": "shaky", "evidence": "failed"}, TODAY)
    assert parse_note(vault.root / "lessons" / "shaky.md").meta["status"] == "archived"


def test_confirm_missing_lesson_is_skipped(vault):
    assert "skipped" in apply_update(vault, {"op": "confirm", "slug": "ghost"}, TODAY)


def test_decay(vault):
    lesson(vault, "stale", 3, "active", last="2026-06-01")   # > 3 weeks ago
    lesson(vault, "fresh", 3, "active", last="2026-07-15")
    actions = apply_decay_and_cap(vault, CFG, TODAY)
    assert any("decay stale" in a for a in actions)
    assert parse_note(vault.root / "lessons" / "stale.md").meta["confidence"] == 2
    assert parse_note(vault.root / "lessons" / "fresh.md").meta["confidence"] == 3


def test_cap_archives_weakest(vault):
    for i, conf in enumerate([5, 4, 3, 3, 3]):
        lesson(vault, f"l{i}-c{conf}", conf, "active")
    apply_decay_and_cap(vault, CFG, TODAY)   # cap = 3
    statuses = {p.stem: parse_note(p).meta["status"]
                for p in (vault.root / "lessons").glob("*.md")}
    assert sum(1 for s in statuses.values() if s == "active") == 3
    assert statuses["l0-c5"] == "active"      # strongest survive
