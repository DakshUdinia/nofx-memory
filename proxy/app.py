"""LLM proxy — OpenAI-compatible passthrough, 127.0.0.1:8787.

NOFX -> proxy -> OpenCode Zen. Responsibilities (plan §2.1):
  - rewrite model to the configured upstream model (config-driven)
  - inject memory from the sidecar into the system prompt (fail-open, 1.5s budget)
  - retry upstream 429/5xx with exponential backoff
  - capture reasoning_content (disk + sidecar) and strip it from the response
  - sanitize reasoning_content out of outbound assistant messages
  - audit-log every injected memory block
  - expose /v1/models and /health; bind localhost only

Run:  uvicorn proxy.app:app --host 127.0.0.1 --port 8787  (from repo root)
Env:  ZEN_API_KEY (required)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from memlib.config import load_config
from memlib.tokens import estimate_tokens

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("proxy")

cfg = load_config()
UPSTREAM = cfg["upstream"]
SIDECAR_URL = f"http://{cfg['sidecar']['host']}:{cfg['sidecar']['port']}"
RETRIEVE_BUDGET = float(cfg["sidecar"]["retrieve_timeout_seconds"])
AUDIT_DIR = Path(cfg["proxy"]["audit_dir"])
REASONING_DIR = Path(cfg["proxy"]["reasoning_dir"])

app = FastAPI(title="nofx-memory-proxy")

# metrics for Phase 5 alerting (fail-open rate = invalid experiment if high)
metrics = {"requests": 0, "injected": 0, "fail_open": 0, "upstream_429": 0,
           "upstream_errors": 0, "reasoning_captured": 0}


def _jsonl(path_dir: Path, record: dict) -> None:
    path = path_dir / f"{datetime.now(timezone.utc).date().isoformat()}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(record) + "\n")


async def fetch_memory(client: httpx.AsyncClient, prompt: str) -> str:
    """Ask the sidecar for a memory block. Any failure or timeout => fail open:
    a trading decision must never block on memory."""
    try:
        r = await client.post(f"{SIDECAR_URL}/retrieve", json={"prompt": prompt},
                              timeout=RETRIEVE_BUDGET)
        r.raise_for_status()
        return r.json().get("memory_block", "") or ""
    except Exception as e:
        metrics["fail_open"] += 1
        log.warning("fail-open: sidecar retrieve failed (%s)", type(e).__name__)
        return ""


def sanitize_outbound(body: dict) -> dict:
    """Rewrite model; drop reasoning_content from any assistant message (DeepSeek
    400s on mishandled reasoning in multi-turn replay); normalize token param."""
    body = dict(body)
    body["model"] = UPSTREAM["model"]
    msgs = []
    for m in body.get("messages", []):
        m = dict(m)
        m.pop("reasoning_content", None)
        msgs.append(m)
    body["messages"] = msgs
    if "max_completion_tokens" in body and "max_tokens" not in body:
        body["max_tokens"] = body.pop("max_completion_tokens")
    return body


def inject_memory(body: dict, memory_block: str) -> dict:
    if not memory_block:
        return body
    msgs = list(body.get("messages", []))
    for i, m in enumerate(msgs):
        if m.get("role") == "system":
            msgs[i] = {**m, "content": f"{m.get('content', '')}\n\n{memory_block}"}
            break
    else:
        msgs.insert(0, {"role": "system", "content": memory_block})
    return {**body, "messages": msgs}


async def call_upstream(client: httpx.AsyncClient, body: dict) -> httpx.Response:
    url = f"{UPSTREAM['base_url'].rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {os.environ.get('ZEN_API_KEY', '')}",
               "Content-Type": "application/json"}
    last = None
    for attempt in range(int(UPSTREAM["max_retries"]) + 1):
        if attempt:
            await asyncio.sleep(float(UPSTREAM["backoff_base_seconds"]) * 2 ** (attempt - 1))
        try:
            resp = await client.post(url, json=body, headers=headers,
                                     timeout=float(UPSTREAM["timeout_seconds"]))
        except httpx.HTTPError as e:
            metrics["upstream_errors"] += 1
            log.warning("upstream attempt %d failed: %s", attempt + 1, e)
            last = e
            continue
        if resp.status_code == 429:
            metrics["upstream_429"] += 1
        if resp.status_code == 429 or resp.status_code >= 500:
            log.warning("upstream %d on attempt %d", resp.status_code, attempt + 1)
            last = resp
            continue
        return resp
    if isinstance(last, httpx.Response):
        return last
    raise last  # exhausted retries on transport errors; NOFX safe mode is the outer breaker


def capture_reasoning(data: dict, trader_hint: str) -> dict:
    """Strip reasoning_content from choices and log it to disk — the canonical
    archive the reflection job reads. (The sidecar's /reasoning endpoint exists
    for split-host deployments; on one host it would duplicate this file.)"""
    for choice in data.get("choices", []):
        msg = choice.get("message", {})
        reasoning = msg.pop("reasoning_content", None)
        if not reasoning:
            continue
        metrics["reasoning_captured"] += 1
        _jsonl(REASONING_DIR, {
            "ts": datetime.now(timezone.utc).isoformat(), "trader": trader_hint,
            "model": data.get("model", ""), "reasoning": reasoning,
            "content_preview": (msg.get("content", "") or "")[:500]})
    return data


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    metrics["requests"] += 1
    body = await request.json()
    user_prompt = next((m.get("content", "") for m in reversed(body.get("messages", []))
                        if m.get("role") == "user"), "")

    async with httpx.AsyncClient() as client:
        memory_block = await fetch_memory(client, user_prompt)
        outbound = inject_memory(sanitize_outbound(body), memory_block)

        _jsonl(AUDIT_DIR, {
            "ts": datetime.now(timezone.utc).isoformat(),
            "requested_model": body.get("model", ""),
            "upstream_model": UPSTREAM["model"],
            "memory_injected": bool(memory_block),
            "memory_tokens": estimate_tokens(memory_block) if memory_block else 0,
            "memory_block": memory_block,
        })
        if memory_block:
            metrics["injected"] += 1

        t0 = time.monotonic()
        resp = await call_upstream(client, outbound)
        latency_ms = int((time.monotonic() - t0) * 1000)

        if resp.status_code != 200:
            log.error("upstream %d after retries (%dms): %s",
                      resp.status_code, latency_ms, resp.text[:300])
            return JSONResponse(status_code=resp.status_code,
                                content={"error": {"message": f"upstream error {resp.status_code}",
                                                   "type": "upstream_error"}})

        data = resp.json()
        if cfg["proxy"]["strip_reasoning"]:
            data = capture_reasoning(data, trader_hint=body.get("user", ""))
        log.info("ok in %dms (memory=%s, %d tok)", latency_ms,
                 bool(memory_block), estimate_tokens(memory_block) if memory_block else 0)
        return JSONResponse(content=data)


@app.get("/v1/models")
async def models():
    # NOFX may probe this on config save; report the model name NOFX is configured with.
    return {"object": "list",
            "data": [{"id": UPSTREAM["model"], "object": "model", "owned_by": "proxy"}]}


@app.get("/health")
async def health():
    return {"status": "ok", "metrics": metrics,
            "fail_open_rate": round(metrics["fail_open"] / metrics["requests"], 4)
            if metrics["requests"] else 0.0}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=cfg["proxy"]["host"], port=cfg["proxy"]["port"])
