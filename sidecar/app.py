"""Memory sidecar — FastAPI, 127.0.0.1:8788.

Endpoints:
  POST /retrieve  {prompt, symbols?}      -> {memory_block, tokens}
  POST /reasoning {decision context, cot} -> 204 (proxy-captured chain of thought)
  GET  /health

Run:  uvicorn sidecar.app:app --host 127.0.0.1 --port 8788  (from repo root)
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel

from memlib.config import load_config
from memlib.tokens import estimate_tokens
from memlib.vault import Vault
from sidecar.retrieval import Retriever
from sidecar.watcher import Watcher

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("sidecar")

cfg = load_config()
vault = Vault(cfg["vault"]["path"])

indexer = None
try:
    from sidecar.indexer import ChromaIndexer
    indexer = ChromaIndexer(cfg["vault"]["path"], cfg["sidecar"]["chroma_dir"])
    indexer.rebuild()
    indexer.query("warmup", 1)  # load the embedding model now, not on the first /retrieve
    indexer.watch()
except Exception:
    log.exception("ChromaDB unavailable — retrieval degrades to confidence-order (still functional)")

retriever = Retriever(vault, cfg, indexer)
watcher = Watcher(cfg)
threading.Thread(target=watcher.run_forever, daemon=True, name="nofx-watcher").start()

app = FastAPI(title="nofx-memory-sidecar")


class RetrieveReq(BaseModel):
    prompt: str
    symbols: list[str] | None = None


class ReasoningReq(BaseModel):
    trader_id: str = "unknown"
    model: str = ""
    reasoning: str
    content_preview: str = ""


@app.post("/retrieve")
def retrieve(req: RetrieveReq):
    block = retriever.memory_block(req.prompt, req.symbols)
    return {"memory_block": block, "tokens": estimate_tokens(block) if block else 0}


@app.post("/reasoning", status_code=204)
def reasoning(req: ReasoningReq):
    day = datetime.now(timezone.utc).date().isoformat()
    path = Path(cfg["proxy"]["reasoning_dir"]) / f"{day}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps({
            "ts": datetime.now(timezone.utc).isoformat(),
            "trader_id": req.trader_id,
            "model": req.model,
            "reasoning": req.reasoning,
            "content_preview": req.content_preview[:500],
        }) + "\n")


@app.get("/health")
def health():
    return {
        "status": "ok",
        "chroma": indexer is not None,
        "lessons": len(vault.lessons()),
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=cfg["sidecar"]["host"], port=cfg["sidecar"]["port"])
