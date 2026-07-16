"""ChromaDB index over lesson + regime notes.

The vault is the source of truth; this index is disposable and rebuilt from
files at any time. A watchdog observer re-indexes on file change so manual
Obsidian edits take effect within seconds.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from memlib.vault import parse_note

log = logging.getLogger("sidecar.indexer")


class ChromaIndexer:
    def __init__(self, vault_root: str | Path, persist_dir: str | Path):
        import chromadb  # imported lazily: heavy, and retrieval degrades gracefully without it

        self.vault_root = Path(vault_root)
        self.client = chromadb.PersistentClient(path=str(persist_dir))
        self.col = self.client.get_or_create_collection("vault")
        self._lock = threading.Lock()

    def rebuild(self) -> int:
        docs, ids, metas = [], [], []
        for sub in ("lessons", "regimes"):
            d = self.vault_root / sub
            if not d.exists():
                continue
            for p in sorted(d.rglob("*.md")):
                n = parse_note(p)
                if n.meta.get("status") == "archived":
                    continue
                docs.append(n.body)
                ids.append(str(p))
                metas.append({"kind": sub})
        with self._lock:
            existing = self.col.get()["ids"]
            if existing:
                self.col.delete(ids=existing)
            if ids:
                self.col.add(documents=docs, ids=ids, metadatas=metas)
        log.info("chroma reindexed: %d notes", len(ids))
        return len(ids)

    def query(self, text: str, n_results: int = 10) -> list[str]:
        with self._lock:
            if self.col.count() == 0:
                return []
            res = self.col.query(query_texts=[text[:4000]],
                                 n_results=min(n_results, self.col.count()))
        return res["ids"][0]

    def watch(self):
        """Start a watchdog observer that rebuilds on any vault .md change."""
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer

        indexer = self
        debounce = threading.Timer(0, lambda: None)

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event):
                nonlocal debounce
                # rebuild() itself reads vault files, which emits opened/
                # closed_no_write events — reacting to those loops forever
                if event.event_type not in ("created", "modified", "moved", "deleted"):
                    return
                if event.is_directory or not str(event.src_path).endswith(".md"):
                    return
                debounce.cancel()
                debounce = threading.Timer(2.0, indexer.rebuild)
                debounce.daemon = True
                debounce.start()

        obs = Observer()
        obs.schedule(Handler(), str(self.vault_root), recursive=True)
        obs.daemon = True
        obs.start()
        return obs
