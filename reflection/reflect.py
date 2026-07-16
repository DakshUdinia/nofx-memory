"""Nightly reflection job: trades + captured reasoning -> postmortems -> lesson
lifecycle (new/confirm/contradict/decay/merge/cap) -> regime note -> git commit.

Run:  python -m reflection.reflect [--date YYYY-MM-DD] [--dry-run]
Cron: 03:30 UTC nightly (see README).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx

from memlib.config import load_config
from memlib.vault import Note, Vault, parse_note

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("reflection")

POSTMORTEM_PROMPT = """You are reviewing one closed crypto perpetuals trade made by an AI trader.

CRITICAL RULE — no hindsight bias: judge the entry thesis ONLY on information
available at entry time (it is included below as the model's reasoning). A losing
trade with a sound thesis is execution/variance, not a thesis failure. A winning
trade with an unsound thesis is luck, not skill. Say which it is.

Trade:
{trade}

Model's reasoning at decision time (may be empty):
{reasoning}

Reply with JSON only:
{{"thesis": "<one sentence: what the entry thesis was>",
 "what_happened": "<one sentence>",
 "verdict": "thesis_failed" | "execution_failed" | "sound_loss" | "sound_win" | "lucky_win",
 "setup": "<short_snake_case setup classification>",
 "postmortem": "<3-5 sentence analysis>"}}"""

LESSON_PROMPT = """You maintain a small library of trading lessons for an AI crypto
perp trader. Below are today's trade postmortems and the current lessons.

Propose lesson updates. Rules:
- Prefer confirming/contradicting existing lessons over creating new ones.
- A new lesson must be a reusable RULE with conditions, not a description of one trade.
- Judge theses on entry-time information only; never write "should have known" lessons.
- At most 2 new lessons per day.

Current lessons (slug: rule):
{lessons}

Today's postmortems:
{postmortems}

Reply with JSON only:
{{"updates": [
  {{"op": "confirm" | "contradict", "slug": "<existing slug>", "evidence": "<one sentence>"}},
  {{"op": "new", "slug": "<new_snake_case_slug>", "scope": ["BTC"] or ["all"],
    "setup": "<setup class>", "rule": "<one short paragraph: rule + conditions>"}}
]}}"""

REGIME_PROMPT = """Summarize the market regime for week {week} in 3-4 sentences
(trend/range, volatility, anything notable) based on this week's closed trades
and daily digests below. If evidence is thin, say "insufficient data" and keep
the prior regime label. End with one line: `regime: trending_up|trending_down|ranging|volatile|unknown`.

{context}"""


def call_llm(cfg: dict, prompt: str) -> str:
    r = httpx.post(
        f"{cfg['upstream']['base_url'].rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {os.environ.get('ZEN_API_KEY', '')}"},
        json={"model": cfg["reflection"]["postmortem_model"],
              "messages": [{"role": "user", "content": prompt}],
              "temperature": 0.2, "max_tokens": 2000},
        timeout=float(cfg["upstream"]["timeout_seconds"]))
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


def extract_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        raise ValueError(f"no JSON in LLM reply: {text[:200]}")
    return json.loads(m.group(0))


def trades_closed_on(vault: Vault, day: date) -> list[Note]:
    out = []
    trades_dir = vault.root / "trades"
    if trades_dir.exists():
        for p in trades_dir.rglob(f"{day.isoformat()}-*.md"):
            out.append(parse_note(p))
    return out


def reasoning_for(cfg: dict, day: date) -> str:
    path = Path(cfg["proxy"]["reasoning_dir"]) / f"{day.isoformat()}.jsonl"
    if not path.exists():
        return ""
    entries = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    return "\n---\n".join(e["reasoning"][:3000] for e in entries[-20:])


# ---- lesson lifecycle ----

def apply_update(vault: Vault, upd: dict, today: date) -> str:
    lessons_dir = vault.root / "lessons"
    op = upd.get("op")
    slug = re.sub(r"[^a-z0-9-]", "", str(upd.get("slug", "")).lower().replace("_", "-"))
    if not slug:
        return "skipped: bad slug"
    path = lessons_dir / f"{slug}.md"

    if op in ("confirm", "contradict"):
        if not path.exists():
            return f"skipped {op} {slug}: no such lesson"
        n = parse_note(path)
        delta = 1 if op == "confirm" else -1
        n.meta["confidence"] = int(n.meta.get("confidence", 0)) + delta
        if op == "confirm":
            n.meta["last_confirmed"] = today.isoformat()
        n.meta["status"] = _status_for(n.meta)
        n.body += f"\n\n{today.isoformat()} {op}: {upd.get('evidence', '')}"
        n.save()
        return f"{op} {slug} -> conf {n.meta['confidence']} ({n.meta['status']})"

    if op == "new":
        if path.exists():
            return f"skipped new {slug}: exists"
        Note(path=path, meta={
            "tags": ["lesson"], "scope": upd.get("scope", ["all"]),
            "setup": upd.get("setup", "unclassified"), "confidence": 1,
            "last_confirmed": today.isoformat(), "status": "probation",
        }, body=str(upd.get("rule", "")).strip()).save()
        return f"new {slug} (probation)"
    return f"skipped unknown op {op!r}"


def _status_for(meta: dict) -> str:
    conf = int(meta.get("confidence", 0))
    if conf <= 0:
        return "archived"
    if conf >= 3:
        return "active"
    return "probation"


def apply_decay_and_cap(vault: Vault, cfg: dict, today: date) -> list[str]:
    actions = []
    decay_cutoff = today - timedelta(weeks=int(cfg["memory"]["decay_weeks"]))
    live = []
    for n in vault.lessons(("active", "probation")):
        last = str(n.meta.get("last_confirmed", "1970-01-01"))
        if date.fromisoformat(last) < decay_cutoff:
            n.meta["confidence"] = int(n.meta.get("confidence", 0)) - 1
            n.meta["last_confirmed"] = today.isoformat()  # reset decay clock
            n.meta["status"] = _status_for(n.meta)
            n.save()
            actions.append(f"decay {n.path.stem} -> conf {n.meta['confidence']} ({n.meta['status']})")
        if n.meta.get("status") != "archived":
            live.append(n)

    cap = int(cfg["memory"]["max_active_lessons"])
    active = [n for n in live if n.meta.get("status") == "active"]
    if len(active) > cap:
        active.sort(key=lambda n: (int(n.meta.get("confidence", 0)),
                                   str(n.meta.get("last_confirmed", ""))))
        for n in active[: len(active) - cap]:
            n.meta["status"] = "archived"
            n.save()
            actions.append(f"cap-archive {n.path.stem}")
    return actions


def git_commit(vault_root: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A", str(vault_root)], cwd=vault_root.parent, check=True)
    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=vault_root.parent)
    if diff.returncode == 0:
        log.info("nothing to commit")
        return
    subprocess.run(["git", "commit", "-m", message], cwd=vault_root.parent, check=True)
    log.info("committed: %s", message)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="YYYY-MM-DD (default: yesterday UTC)")
    ap.add_argument("--dry-run", action="store_true", help="skip LLM-applied writes and git commit")
    args = ap.parse_args()

    cfg = load_config()
    vault = Vault(cfg["vault"]["path"])
    day = (date.fromisoformat(args.date) if args.date
           else (datetime.now(timezone.utc) - timedelta(days=1)).date())
    log.info("reflecting on %s", day)

    trades = trades_closed_on(vault, day)
    summary: list[str] = []
    postmortems: list[dict] = []
    # Only postmortems *generated this run* drive lesson updates. Re-running the
    # job for a day whose postmortems already exist must NOT re-confirm lessons a
    # second time — double-counting confidence would corrupt the anti-poisoning
    # signal the lesson lifecycle depends on.
    fresh_postmortems: list[dict] = []

    # 1-2. postmortem per trade
    reasoning_blob = reasoning_for(cfg, day)
    for t in trades:
        pm_path = vault.postmortem_path(day, int(t.meta.get("position_id", 0)))
        if pm_path.exists():
            postmortems.append(parse_note(pm_path).meta)
            continue
        try:
            pm = extract_json(call_llm(cfg, POSTMORTEM_PROMPT.format(
                trade=json.dumps(t.meta, default=str), reasoning=reasoning_blob[:6000])))
        except Exception as e:
            log.warning("postmortem failed for %s: %s", t.path.stem, e)
            continue
        Note(path=pm_path, meta={"tags": ["postmortem"], "trade": t.path.stem,
                                 "verdict": pm.get("verdict"), "setup": pm.get("setup")},
             body=f"**Thesis:** {pm.get('thesis')}\n\n**What happened:** "
                  f"{pm.get('what_happened')}\n\n{pm.get('postmortem')}").save()
        t.meta["setup"] = pm.get("setup", t.meta.get("setup"))
        t.save()
        postmortems.append(pm)
        fresh_postmortems.append(pm)
        summary.append(f"postmortem {t.path.stem}: {pm.get('verdict')}")

    # 3. lesson updates — driven only by this run's fresh postmortems (idempotent)
    if fresh_postmortems and not args.dry_run:
        lessons_txt = "\n".join(f"{n.path.stem}: {' '.join(n.body.split())[:200]}"
                                for n in vault.lessons(("active", "probation")))
        try:
            proposal = extract_json(call_llm(cfg, LESSON_PROMPT.format(
                lessons=lessons_txt, postmortems=json.dumps(fresh_postmortems))))
            for upd in proposal.get("updates", [])[:10]:
                summary.append(apply_update(vault, upd, day))
        except Exception as e:
            log.warning("lesson update failed: %s", e)

    # 4. decay + cap
    summary += apply_decay_and_cap(vault, cfg, day)

    # 5. weekly regime note (only on the day's actual week)
    iso = day.isocalendar()
    regime_path = vault.root / "regimes" / f"{iso.year}-W{iso.week:02d}.md"
    daily = vault.daily_path(day)
    context = (daily.read_text() if daily.exists() else "") + "\n" + \
              "\n".join(json.dumps(p) for p in postmortems)
    if not args.dry_run and (trades or not regime_path.exists()):
        try:
            body = call_llm(cfg, REGIME_PROMPT.format(week=f"{iso.year}-W{iso.week:02d}",
                                                      context=context[:8000]))
            m = re.search(r"regime:\s*(\w+)", body)
            Note(path=regime_path, meta={"tags": ["regime"], "week": f"{iso.year}-W{iso.week:02d}",
                                         "regime": m.group(1) if m else "unknown",
                                         "updated": day.isoformat()}, body=body).save()
            summary.append("regime note updated")
        except Exception as e:
            log.warning("regime update failed: %s", e)

    # 6. commit
    for line in summary:
        log.info("  %s", line)
    if not args.dry_run:
        git_commit(vault.root, f"reflect({day}): {len(trades)} trades, "
                               f"{len(postmortems)} postmortems, {len(summary)} actions")


if __name__ == "__main__":
    main()
