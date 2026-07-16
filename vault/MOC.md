# Trading Memory — Map of Content

Source of truth for the NOFX memory layer. Everything here is injected into
trading prompts (subject to status/confidence rules) — **edit with intent**.
ChromaDB is a disposable index derived from these files; deleting a note here
removes it from the model's memory on the next re-index (seconds).

## Structure

- [[trades]] — `trades/{SYMBOL}/{date}-{id}.md`, one note per closed position (auto-generated; don't hand-edit)
- [[lessons]] — `lessons/{slug}.md`, distilled reusable rules (the payload; hand-editing encouraged)
- [[regimes]] — `regimes/{year}-W{week}.md`, weekly market-state notes
- [[daily]] — `daily/{date}.md`, auto-generated daily digests
- [[postmortems]] — `postmortems/{date}-{id}.md`, per-trade reflection output

## Lesson lifecycle

`probation` (new, <3 confirmations) → `active` (≥3, full-weight injection) →
`archived` (confidence decayed to 0, or force-archived by the 40-lesson cap).
Contradictions subtract confidence; unconfirmed lessons decay weekly.

## Weekly human review (10 minutes, the cheapest defense)

1. Open graph view, scan `lessons/` for anything that reads confidently wrong.
2. Check `status: probation` lessons — kill hindsight-biased ones.
3. Delete = forget (git makes it reversible).
