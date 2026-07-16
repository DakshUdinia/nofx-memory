# NOFX SQLite Schema — Recon Notes (Phase 1 deliverable)

Source: read from `~/nofx` (GORM models, SQLite driver). NOFX creates tables via
`AutoMigrate`; column names below are the effective SQLite columns.

**Access rule for the sidecar:** open read-only (`file:...?mode=ro`), WAL-aware,
never write. NOFX's DB file is typically `nofx.db` in its data dir (docker volume
or repo root, depending on deployment).

## `decision_records`  (store/decision.go)

One row per trading cycle per trader. This is the write-back source for
decisions + captured chain-of-thought.

| column | type | notes |
|---|---|---|
| id | INTEGER PK autoincrement | high-water mark key |
| trader_id | TEXT, indexed (trader+time) | |
| cycle_number | INTEGER | |
| timestamp | DATETIME (UTC) | indexed desc |
| system_prompt | TEXT | full system prompt sent |
| input_prompt | TEXT | full user prompt sent |
| cot_trace | TEXT | model reasoning_content as parsed by NOFX (empty if proxy strips it — proxy captures it instead) |
| decision_json | TEXT | |
| raw_response | TEXT | raw AI response |
| candidate_coins | TEXT (JSON array) | |
| execution_log | TEXT (JSON array) | |
| decisions | TEXT (JSON array of DecisionAction) | action/symbol/quantity/leverage/price/stop_loss/take_profit/confidence/reasoning/order_id/timestamp/success/error |
| success | BOOLEAN | |
| error_message | TEXT | |
| ai_request_duration_ms | INTEGER | |
| created_at | DATETIME | |

## `trader_positions`  (store/position.go, `TraderPosition`)

One row per position; `status` transitions OPEN → CLOSED. Write-back source for
trade notes.

| column | type | notes |
|---|---|---|
| id | INTEGER PK | |
| trader_id | TEXT, indexed | |
| exchange_id / exchange_type / exchange_position_id | TEXT | |
| symbol | TEXT | |
| side | TEXT | long/short |
| entry_quantity, quantity | REAL | |
| entry_price | REAL | |
| entry_order_id | TEXT | |
| entry_time | INTEGER | **Unix ms UTC** |
| exit_price | REAL | 0 until closed |
| exit_order_id | TEXT | |
| exit_time | INTEGER | **Unix ms UTC**, 0 = not set |
| realized_pnl | REAL | |
| fee | REAL | |
| leverage | INTEGER | |
| status | TEXT | `OPEN` / `CLOSED`, indexed |
| close_reason | TEXT | |
| source | TEXT | default `system` |
| created_at, updated_at | INTEGER | Unix ms UTC |

Closed-trade detector: `status = 'CLOSED' AND exit_time > :highwater` ordered by
`exit_time` (id is not monotonic w.r.t. close order).

## `trader_equity_snapshots`  (store/equity.go)

Per-trader equity time series — the A/B metric source (max drawdown, return).

| column | type |
|---|---|
| id | INTEGER PK |
| trader_id | TEXT, indexed (trader+time) |
| timestamp | DATETIME |
| total_equity | REAL |
| balance | REAL |
| available_balance | REAL |
| unrealized_pnl | REAL |
| position_count | INTEGER |
| margin_used_pct | REAL |

## Other tables (not consumed, listed for completeness)

`system_config`, `users`, AI model config, exchanges, `traders`, strategies,
`equity` migration source (`decision_account_snapshots`, legacy), orders, grids,
telegram config, AI charges. The sidecar never touches these.

## Schema drift guard

Sidecar startup runs `PRAGMA table_info` on `decision_records`,
`trader_positions`, `trader_equity_snapshots` and fails loudly if a consumed
column is missing (plan §4: pin NOFX version; detect drift on update).
