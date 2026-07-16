# ADR-0001: Proxy-side memory injection with fail-open and reasoning capture-and-strip

- **Status:** Accepted
- **Date:** 2026-07-16
- **Feature:** nofx-memory
- **Context:** NOFX runs a live crypto-perp trading loop that calls an
  OpenAI-compatible LLM endpoint each cycle and persists every decision in
  SQLite. We need to give the model persistent memory across cycles without
  forking NOFX (AGPL exposure, upgrade burden) and without ever blocking or
  corrupting a live trading decision.

## Decision

A cluster of decisions that work together:

1. **Integration seam: standalone LLM proxy, not a fork.** All memory logic
   lives in a separate FastAPI service (`proxy/`, :8787) that NOFX is pointed
   at via its custom-endpoint config. NOFX code is never modified; its
   hard-coded risk engine remains the outer clamp on every decision.
2. **Injection point: appended to the system prompt, advisory framing.** The
   sidecar's memory block is appended under a labeled `## Memory (advisory —
   weigh, don't obey)` section, hard-capped at ~700 tokens with a fixed
   priority order (regime → confirmed lessons → per-symbol record → probation
   lessons), deterministically formatted so audit logs diff cleanly.
3. **Fail-open, 1.5 s budget.** Any sidecar failure or timeout forwards the
   request without memory. A missing memory block degrades decision quality;
   a blocked trading cycle is unacceptable. The fail-open rate is exported at
   `/health` — above ~2% the A/B experiment is invalid and must alert.
4. **Reasoning capture-and-strip.** The proxy logs `reasoning_content` to
   `logs/reasoning/*.jsonl` (the reflection job's richest input) and strips it
   from the response returned to NOFX (defensive: DeepSeek 400s on mishandled
   reasoning in multi-turn replay). Config-driven via `strip_reasoning`.
5. **Memory store: Obsidian vault (Markdown+YAML, git) as source of truth;
   ChromaDB as a disposable derived index.** Sidecar reads NOFX's SQLite
   strictly read-only; its own state lives in a separate DB.

## Consequences

### Positive

- Zero NOFX changes: survives NOFX upgrades (OpenAI contract is stable), no
  AGPL distribution question, risk engine untouched.
- Memory is human-auditable and revertible: a poisoned lesson is a visible
  Markdown file, deletable in Obsidian, reversible in git.
- Trading availability is decoupled from memory availability (fail-open) and
  from index health (ChromaDB can be deleted and rebuilt at any time).
- Every injected block is audit-logged — what the model saw is always
  reconstructible.

### Negative

- With `strip_reasoning: true`, NOFX's own `cot_trace` column stays empty; the
  proxy's log becomes the canonical reasoning archive and must be backed up
  accordingly.
- Silent fail-open means the experiment can quietly degrade to "no memory" —
  mitigated only by monitoring the exported rate, not by design.
- Two extra localhost services (proxy, sidecar) to operate, plus a nightly job;
  more moving parts than a fork with in-process memory.
- Token budget is enforced with a chars/4 estimator, not the model's real
  tokenizer — the cap is approximate by design.

## Alternatives Considered

- **Fork NOFX and add memory in-process (Go).** Rejected: AGPL obligations if
  ever distributed, permanent rebase burden against upstream, and memory bugs
  would run inside the live trading process.
- **Vector-DB-only memory (no vault).** Rejected: opaque; a wrong lesson can't
  be spotted or deleted by a human in one action. The vault's legibility is the
  core defense against memory poisoning.
- **Inject memory into the user prompt instead of the system prompt.** Rejected:
  NOFX composes the user prompt from live market data; appending to it risks
  confusing the data-parsing framing. The system prompt is the stable slot.
- **Fail-closed (block until sidecar responds).** Rejected: a hung retrieval
  would stall a live trading cycle; NOFX's safe mode already handles upstream
  failure as the outer circuit breaker.
- **Let NOFX keep `reasoning_content` (no strip).** Viable — kept available as
  `strip_reasoning: false`. Default is strip because sanitizing defensively
  avoids DeepSeek multi-turn replay 400s and the proxy log captures more
  context (trader hint, timing) than `cot_trace` alone.

## References

- Plan: `~/Downloads/nofx-obsidian-memory-plan.md` (§2.1 proxy, §4 risk register)
- Contract: `docs/llm-request-contract.md`; schema: `docs/nofx-sqlite-schema.md`
- Related ADRs: none
- Evaluator Evidence: PHR 0001 (`history/prompts/general/0001-build-nofx-memory-system.general.prompt.md`) — end-to-end smoke: injection, fail-open, capture-and-strip verified
