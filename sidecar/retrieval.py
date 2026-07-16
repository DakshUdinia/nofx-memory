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
    return (f"- {m.get('closed', '?')[:10]} {m.get('symbol')} {m.get('direction')} "
            f"{m.get('leverage')}x -> {m.get('outcome')} {m.get('pnl_pct'):+.2f}%"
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

        sections: list[str] = []
        # reserve headroom for the newlines that join sections at the end,
        # so the *final* block always lands under the budget
        used = estimate_tokens(HEADER) + 16

        def try_add(text: str) -> bool:
            nonlocal used
            t = estimate_tokens(text)
            if used + t > budget:
                return False
            sections.append(text)
            used += t
            return True

        # 1. regime
        regime = self.vault.current_regime()
        if regime:
            body = " ".join(regime.body.split())
            try_add(f"### Market regime ({regime.meta.get('week', '?')})\n{body}\n")

        # 2. active lessons (reranked)
        active = self._rank(self.vault.lessons_for_symbols(syms or ["all"], ("active",)), prompt)
        lines = []
        for n in active:
            line = _lesson_line(n)
            if used + estimate_tokens(line) + 8 > budget:
                break
            lines.append(line)
            used += estimate_tokens(line)
        if lines:
            sections.append("### Lessons (confirmed)\n" + "\n".join(lines) + "\n")
            used += 8

        # 3. recent per-symbol track record
        per = int(mem["recent_trades_per_symbol"])
        for sym in syms:
            trades = self.vault.recent_trades(sym, per)
            if not trades:
                continue
            block = f"### Recent {sym} trades\n" + "\n".join(_trade_line(n) for n in trades) + "\n"
            if not try_add(block):
                break

        # 4. probation lessons if space remains
        probation = self._rank(self.vault.lessons_for_symbols(syms or ["all"], ("probation",)), prompt)
        lines = []
        for n in probation:
            line = _lesson_line(n)
            if used + estimate_tokens(line) + 8 > budget:
                break
            lines.append(line)
            used += estimate_tokens(line)
        if lines:
            sections.append("### Lessons (unconfirmed — low weight)\n" + "\n".join(lines) + "\n")

        if not sections:
            return ""
        return HEADER + "\n" + "\n".join(sections)
