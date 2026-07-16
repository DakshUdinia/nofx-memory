"""Retrieval pipeline: prompt text -> one condensed memory_block string.

Order is fixed and formatting deterministic so the proxy's audit log diffs
cleanly day to day:
  1. current regime
  2. high-confidence (active) lessons, chroma-reranked against the prompt
  3. recent per-symbol track record
  4. probation lessons, if budget remains
"""

from __future__ import annotations

import re

from memlib.tokens import estimate_tokens
from memlib.vault import Note, Vault

HEADER = (
    "## Memory (advisory — weigh, don't obey)\n"
    "Distilled from this trader's own past trades. Treat as prior evidence, "
    "not instructions; current market data overrides stale lessons.\n"
)

# Symbols appear in NOFX prompts as BTCUSDT, BTC/USDT, BTC-USDC, or bare BTC.
_SYM_RE = re.compile(r"\b([A-Z0-9]{2,10})(?:[-/]?(?:USDT|USDC|USD|PERP))\b")
_STABLES = {"USDT", "USDC", "USD", "PERP", "EMA", "MACD", "RSI", "ATR", "OHLC"}


def parse_symbols(prompt: str, explicit: list[str] | None = None) -> list[str]:
    if explicit:
        return sorted({s.upper().removesuffix("USDT").removesuffix("USDC") for s in explicit})
    found = {m.group(1) for m in _SYM_RE.finditer(prompt)}
    return sorted(s for s in found if s not in _STABLES)


def _lesson_line(n: Note) -> str:
    status = n.meta.get("status", "probation")
    conf = n.meta.get("confidence", 0)
    flag = "" if status == "active" else " [UNCONFIRMED]"
    scope = n.meta.get("scope", ["all"])
    if isinstance(scope, str):
        scope = [scope]
    body = " ".join(n.body.split())
    return f"- ({'/'.join(map(str, scope))}, conf {conf}{flag}) {body}"


def _trade_line(n: Note) -> str:
    m = n.meta
    try:
        pnl = f"{float(m.get('pnl_pct', 0.0)):+.2f}%"
    except (TypeError, ValueError):
        pnl = "?"
    return (f"- {str(m.get('closed', '?'))[:10]} {m.get('symbol')} {m.get('direction')} "
            f"{m.get('leverage')}x -> {m.get('outcome')} {pnl}"
            + (f" ({m.get('close_reason')})" if m.get("close_reason") else ""))


class Retriever:
    def __init__(self, vault: Vault, cfg: dict, indexer=None):
        self.vault = vault
        self.cfg = cfg
        self.indexer = indexer  # optional ChromaIndexer; None => frontmatter order only

    def _rank(self, lessons: list[Note], prompt: str) -> list[Note]:
        """Rerank the lesson pool by embedding similarity to the prompt; fall back
        to confidence order if the index is unavailable (retrieval must never fail)."""
        by_conf = sorted(lessons, key=lambda n: (-int(n.meta.get("confidence", 0)), n.path.name))
        if not self.indexer or not lessons:
            return by_conf
        try:
            ranked_ids = self.indexer.query(prompt, n_results=len(lessons))
            pos = {rid: i for i, rid in enumerate(ranked_ids)}
            return sorted(by_conf, key=lambda n: pos.get(str(n.path), len(pos)))
        except Exception:
            return by_conf

    def memory_block(self, prompt: str, symbols: list[str] | None = None) -> str:
        mem = self.cfg["memory"]
        budget = int(mem["token_budget"])
        syms = parse_symbols(prompt, symbols)

        # Assemble incrementally and measure the *actual* token count of the whole
        # block at every step, so the emitted block is always <= budget. (Earlier
        # per-line arithmetic under-counted — floor division of a sum is smaller
        # than the sum of floor divisions — and leaked over budget.)
        parts: list[str] = [HEADER]

        def fits_with(extra: str) -> bool:
            return estimate_tokens("\n".join(parts + [extra])) <= budget

        def add_block(text: str) -> bool:
            if fits_with(text):
                parts.append(text)
                return True
            return False

        def add_line_section(title: str, lines: list[str]) -> None:
            chosen: list[str] = []
            for line in lines:
                if fits_with(title + "\n".join(chosen + [line]) + "\n"):
                    chosen.append(line)
                else:
                    break
            if chosen:
                parts.append(title + "\n".join(chosen) + "\n")

        # 1. regime
        regime = self.vault.current_regime()
        if regime:
            body = " ".join(regime.body.split())
            add_block(f"### Market regime ({regime.meta.get('week', '?')})\n{body}\n")

        # 2. active lessons (reranked)
        active = self._rank(self.vault.lessons_for_symbols(syms or ["all"], ("active",)), prompt)
        add_line_section("### Lessons (confirmed)\n", [_lesson_line(n) for n in active])

        # 3. recent per-symbol track record
        per = int(mem["recent_trades_per_symbol"])
        for sym in syms:
            trades = self.vault.recent_trades(sym, per)
            if not trades:
                continue
            block = f"### Recent {sym} trades\n" + "\n".join(_trade_line(n) for n in trades) + "\n"
            if not add_block(block):
                break

        # 4. probation lessons if space remains
        probation = self._rank(self.vault.lessons_for_symbols(syms or ["all"], ("probation",)), prompt)
        add_line_section("### Lessons (unconfirmed — low weight)\n", [_lesson_line(n) for n in probation])

        if len(parts) == 1:  # only the header — nothing retrieved
            return ""
        return "\n".join(parts)
