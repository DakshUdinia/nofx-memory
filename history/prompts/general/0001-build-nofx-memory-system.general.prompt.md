---
id: 0001
title: Build NOFX Obsidian memory system
stage: general
date: 2026-07-16
surface: agent
model: claude-fable-5
feature: none
branch: master
user: dikky
command: none
labels: ["nofx", "memory", "obsidian", "trading", "proxy", "sidecar"]
links:
  spec: null
  ticket: null
  adr: null
  pr: null
files:
  - docs/nofx-sqlite-schema.md
  - docs/llm-request-contract.md
  - config.yaml
  - memlib/config.py
  - memlib/vault.py
  - memlib/tokens.py
  - vault/MOC.md
  - vault/lessons/*.md (7 seed lessons)
  - vault/regimes/2026-W29.md
  - sidecar/app.py
  - sidecar/retrieval.py
  - sidecar/indexer.py
  - sidecar/watcher.py
  - proxy/app.py
  - reflection/reflect.py
  - abtest/compare.py
  - ops/*.service, ops/*.timer
  - tests/test_retrieval.py
  - tests/test_lessons.py
tests:
  - tests/test_retrieval.py (7 tests: symbol parsing, determinism, priority order, scoping, token budget, empty vault)
  - tests/test_lessons.py (6 tests: lifecycle transitions, decay, cap)
  - end-to-end smoke: mock upstream + fake NOFX DB — injection, model rewrite, reasoning capture/strip, audit log, fail-open, watcher note generation, reflection dry-run, A/B compare
---

## Prompt

/home/dikky/Downloads/nofx-obsidian-memory-plan.md . start making the project as per the plan.

## Response

Built `~/nofx-memory` implementing Phases 1–3 of the plan with NOFX untouched:

- **Phase 1 recon** from the existing `~/nofx` clone: documented `decision_records`,
  `trader_positions`, `trader_equity_snapshots` schemas and the mcp/client.go
  OpenAI-compatible request contract (single-turn system+user, Bearer auth,
  reasoning_content parsed into cot_trace).
- **Vault**: MOC, 7 seed lessons (active/probation), W29 regime note.
- **Sidecar :8788**: read-only WAL polling watcher → trade notes + daily digest +
  raw decision log; ChromaDB index (rebuild-on-edit via watchdog, disposable);
  deterministic /retrieve with fixed priority order under a 700-token budget.
- **Proxy :8787**: model rewrite, memory injection into system prompt (advisory
  framing), 1.5s fail-open, retries w/ backoff, reasoning capture-and-strip,
  per-request audit log, /v1/models, /health with fail-open-rate metric.
- **Reflection job**: postmortems (anti-hindsight-bias prompt), lesson
  confirm/contradict/new with probation→active at conf≥3, weekly decay, 40-cap,
  regime note, git commit.
- **A/B harness**: realized return, win rate, max drawdown, risk-adjusted,
  decision-distribution drift.

12 unit tests pass; end-to-end smoke verified against a mock Zen upstream and a
schema-accurate fake NOFX DB. Two bugs found and fixed during smoke: watchdog
"opened" events caused an infinite chroma reindex loop (starved /retrieve into
permanent fail-open), and double reasoning logging (proxy disk + sidecar forward
to the same directory). Committed as d3b6c1a.
