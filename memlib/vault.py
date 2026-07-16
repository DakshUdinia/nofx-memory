"""Vault access: YAML-frontmatter Markdown notes as plain files.

The vault is the source of truth; every function here is deliberately dumb
file I/O so the whole memory state stays hand-editable in Obsidian and
diffable in git.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import yaml

FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)


@dataclass
class Note:
    path: Path
    meta: dict = field(default_factory=dict)
    body: str = ""

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fm = yaml.safe_dump(self.meta, sort_keys=False, allow_unicode=True).strip()
        self.path.write_text(f"---\n{fm}\n---\n\n{self.body.strip()}\n")


def parse_note(path: Path) -> Note:
    text = path.read_text()
    m = FRONTMATTER_RE.match(text)
    if not m:
        return Note(path=path, meta={}, body=text)
    meta = yaml.safe_load(m.group(1)) or {}
    return Note(path=path, meta=meta, body=text[m.end():].strip())


def _notes_in(directory: Path) -> list[Note]:
    if not directory.exists():
        return []
    return [parse_note(p) for p in sorted(directory.rglob("*.md"))]


class Vault:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    # ---- lessons ----

    def lessons(self, statuses: tuple[str, ...] = ("active", "probation")) -> list[Note]:
        return [
            n for n in _notes_in(self.root / "lessons")
            if n.meta.get("status", "probation") in statuses
        ]

    def lessons_for_symbols(self, symbols: list[str],
                            statuses: tuple[str, ...] = ("active", "probation")) -> list[Note]:
        wanted = {s.upper() for s in symbols}
        out = []
        for n in self.lessons(statuses):
            scope = n.meta.get("scope", ["all"])
            if isinstance(scope, str):
                scope = [scope]
            scope = {str(s).upper() for s in scope}
            if "ALL" in scope or scope & wanted:
                out.append(n)
        return out

    # ---- regimes ----

    def current_regime(self, now: datetime | None = None) -> Note | None:
        now = now or datetime.now(timezone.utc)
        iso = now.isocalendar()
        path = self.root / "regimes" / f"{iso.year}-W{iso.week:02d}.md"
        if path.exists():
            return parse_note(path)
        # fall back to the most recent regime note
        notes = _notes_in(self.root / "regimes")
        return notes[-1] if notes else None

    # ---- trades ----

    def trade_note_path(self, symbol: str, closed: datetime, position_id: int) -> Path:
        return (self.root / "trades" / symbol.upper()
                / f"{closed.date().isoformat()}-{position_id}.md")

    def recent_trades(self, symbol: str, limit: int = 5) -> list[Note]:
        directory = self.root / "trades" / symbol.upper()
        if not directory.exists():
            return []
        # Trade files are named `{close-date}-{id}.md`, so a lexical sort of the
        # paths is date-dominant: the tail holds the most recent trades. Parse
        # only that tail (not every note) so retrieval stays fast as the vault
        # grows to thousands of trades over the A/B window. Buffer generously so
        # intra-day id/close-time skew can't push a genuine top-`limit` out.
        paths = sorted(directory.rglob("*.md"))
        tail = paths[-max(limit * 8, 40):]
        notes = [parse_note(p) for p in tail]
        notes.sort(key=lambda n: str(n.meta.get("closed", "")), reverse=True)
        return notes[:limit]

    # ---- daily ----

    def daily_path(self, day: date) -> Path:
        return self.root / "daily" / f"{day.isoformat()}.md"

    def postmortem_path(self, day: date, position_id: int) -> Path:
        return self.root / "postmortems" / f"{day.isoformat()}-{position_id}.md"
