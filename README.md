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

## One-time setup

New machine? One command does all of the below (venv, deps, NOFX clone/secrets,
config paths, smoke test) and is safe to re-run any time:

```bash
./bootstrap.sh
```

It does **not** install Obsidian (optional viewer — install it wherever you do
the weekly lesson review) and does not build NOFX (it prints the build/docker
command if needed). Manual equivalent:

```bash
cd ~/nofx-memory
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env             # then put the REAL ZEN_API_KEY in .env (never in config.yaml or git)
```

Then check `config.yaml`:

- `sidecar.nofx_db` must point at NOFX's actual SQLite file (e.g.
  `/home/dikky/nofx/nofx.db`). Until NOFX has run once and created it, the
  watcher just retries quietly — the sidecar still serves `/retrieve`.
- Everything else works out of the box; ports are `8787` (proxy) and `8788`
  (sidecar), both localhost-only.

## Running the full stack

There are four moving parts. The **watcher runs inside the sidecar** (a
background thread — no separate process), so day-to-day you start exactly two
services; the reflection job is a nightly one-shot.

| # | what | how it runs |
|---|---|---|
| 1 | sidecar `:8788` (retrieval + NOFX watcher) | long-running service |
| 2 | proxy `:8787` (memory injection) | long-running service |
| 3 | reflection job | nightly one-shot (cron / systemd timer) |
| 4 | A/B comparison | run by hand whenever you want numbers |

### Option A — one terminal: `./stack.sh` (dev)

`stack.sh` runs the **entire stack** — NOFX backend (:8080), NOFX frontend
(:3000), sidecar and proxy — as background processes with per-service logs
under `logs/stack/`. The stack keeps running after you close the terminal.

```bash
cd ~/nofx-memory
./stack.sh start      # brings up all four; [skip]s anything already on its port
./stack.sh status     # what's up / down
./stack.sh logs       # follow all logs live (Ctrl+C stops watching, not the stack)
./stack.sh stop       # stops all four
```

Manual equivalent (one terminal per service, always from the repo root —
module imports and relative `config.yaml` paths resolve against it):

```bash
cd ~/nofx-memory && .venv/bin/uvicorn sidecar.app:app --host 127.0.0.1 --port 8788
cd ~/nofx-memory && .venv/bin/uvicorn proxy.app:app --host 127.0.0.1 --port 8787
```

### Option B — systemd (Phase 4/5, survives reboots)

```bash
mkdir -p ~/.config/systemd/user
cp ops/nofx-memory-{sidecar,proxy,reflect}.service ops/nofx-memory-reflect.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now nofx-memory-sidecar nofx-memory-proxy
systemctl --user enable --now nofx-memory-reflect.timer   # nightly 03:30 UTC
loginctl enable-linger $USER    # keep user services running when logged out
```

### Verify it's actually up

```bash
curl -s http://127.0.0.1:8788/health   # {"status":"ok","chroma":true,"lessons":7}
curl -s http://127.0.0.1:8787/health   # {"status":"ok","metrics":{...},"fail_open_rate":0.0}
curl -s http://127.0.0.1:8787/v1/models

# end-to-end smoke test: memory retrieval for a BTC prompt
curl -s http://127.0.0.1:8788/retrieve -H 'content-type: application/json' \
     -d '{"prompt":"Market data for BTCUSDT RSI 55"}'
```

`"chroma": false` in the sidecar health means ChromaDB failed to load —
retrieval still works but ranks lessons by confidence instead of embedding
similarity. Fine for a smoke test, not what you want for the A/B run.

### Point NOFX at the proxy

In NOFX's AI provider settings: endpoint `http://127.0.0.1:8787/v1`, any dummy
API key, any model name — the proxy rewrites the model to `upstream.model` from
`config.yaml` and holds the only real Zen key. Watch it work:

```bash
tail -f logs/audit/$(date -u +%F).jsonl      # what memory each request got
tail -f logs/reasoning/$(date -u +%F).jsonl  # captured chain-of-thought
curl -s http://127.0.0.1:8787/health         # fail_open_rate must stay < 0.02
```

### Reflection job (nightly)

Systemd timer above, or cron:

```cron
30 3 * * * cd /home/dikky/nofx-memory && .venv/bin/python -m reflection.reflect >> logs/reflect.log 2>&1
```

Manual runs: `--date YYYY-MM-DD` reflects a specific day, `--dry-run` skips
lesson writes and the git commit. Re-running a day is safe — postmortems that
already exist are not regenerated and do not re-confirm lessons.

```bash
.venv/bin/python -m reflection.reflect --date 2026-07-15 --dry-run
```

### A/B comparison (Phase 4)

With two traders configured in NOFX (one through the proxy, one straight to Zen):

```bash
.venv/bin/python -m abtest.compare --memory t2-memory --control t1-control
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
