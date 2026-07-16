"""Shared config loader. All services read config.yaml from the repo root and
secrets from the environment (.env is loaded if present)."""

import os
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def load_config(path: str | Path | None = None) -> dict:
    _load_dotenv(REPO_ROOT / ".env")
    cfg_path = Path(path or os.environ.get("NOFX_MEMORY_CONFIG") or REPO_ROOT / "config.yaml")
    with open(cfg_path) as f:
        cfg = yaml.safe_load(f)
    # Resolve relative paths against the repo root so services can run from anywhere.
    for section, key in [
        ("proxy", "audit_dir"),
        ("proxy", "reasoning_dir"),
        ("sidecar", "state_db"),
        ("sidecar", "chroma_dir"),
        ("vault", "path"),
    ]:
        p = Path(cfg[section][key])
        if not p.is_absolute():
            cfg[section][key] = str(REPO_ROOT / p)
    return cfg
