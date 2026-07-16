# nofx-memory — Obsidian hybrid memory layer for NOFX

Persistent, human-auditable memory for the NOFX AI trading terminal. NOFX itself
is **untouched**: we integrate at its custom LLM endpoint (inbound memory
injection) and its SQLite store (outbound write-back). Plan:
`~/Downloads/nofx-obsidian-memory-plan.md`.

```
NOFX ──custom endpoint──► proxy :8787 ──► OpenCode Zen (deepseek-v4-flash-free)
  │                          │ /retrieve (fail-open ≤1.5s)
  └──SQLite (read-only)──► sidecar :8788 ◄──► vault/ (Obsidian, git)
                              │
                     nightly reflection job
```

## Components

| dir | what |
|---|---|
| `proxy/` | OpenAI-compatible passthrough: model rewrite, memory injection, reasoning capture, audit log |
| `sidecar/` | `/retrieve` pipeline (frontmatter filter + ChromaDB rerank, 700-token budget), NOFX SQLite watcher → trade notes |
| `vault/` | Obsidian vault — the memory itself. Lessons are hand-editable; delete = forget |
| `reflection/` | nightly: postmortems → lesson confirm/contradict/decay/cap → regime note → git commit |
| `abtest/` | Phase 4 A/B metrics: memory trader vs control |
| `docs/` | Phase 1 recon: NOFX schema + LLM request contract |

## Setup

```bash
cd ~/nofx-memory
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # put the real ZEN_API_KEY in .env
# check sidecar.nofx_db in config.yaml points at NOFX's SQLite file
```

Run (two terminals, or the systemd units in `ops/`):

```bash
.venv/bin/uvicorn sidecar.app:app --host 127.0.0.1 --port 8788
.venv/bin/uvicorn proxy.app:app  --host 127.0.0.1 --port 8787
```

Point NOFX's AI provider at `http://127.0.0.1:8787/v1` with any dummy key and
any model name (the proxy rewrites it to `upstream.model` from `config.yaml`).

Nightly reflection (03:30 UTC):

```cron
30 3 * * * cd /home/dikky/nofx-memory && .venv/bin/python -m reflection.reflect >> logs/reflect.log 2>&1
```

Open `vault/` as an Obsidian vault for the weekly 10-minute lesson review.

## Tests

```bash
.venv/bin/pytest tests/ -q
```

## Phase status (per plan §3)

- [x] Phase 1 — recon: `docs/nofx-sqlite-schema.md`, `docs/llm-request-contract.md`
- [x] Phase 2 — vault scaffold, 7 seed lessons, sidecar (watcher/index/retrieve), retrieval tests
- [x] Phase 3 — proxy (passthrough → injection → reasoning capture → audit log)
- [ ] Phase 4 — shadow A/B, 2–4 weeks, minimum size (`python -m abtest.compare --memory <id> --control <id>`)
- [ ] Phase 5 — hardening: systemd units in `ops/`, watch `/health` fail-open rate (<2% or the experiment is invalid)

## Safety rails (do not remove)

- Sidecar opens NOFX's DB **read-only**; it never writes there.
- Proxy **fails open**: sidecar down ⇒ trade proceeds without memory.
- Lessons need ≥3 confirmations to be `active`; unconfirmed decay; 40-lesson cap.
- Everything trades at minimum viable size until Phase 4 concludes. NOFX's risk
  engine remains the hard clamp on every decision.
