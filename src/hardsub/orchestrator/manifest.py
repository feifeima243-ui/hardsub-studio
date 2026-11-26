"""manifest 读写（原子写）。"""

from __future__ import annotations

import json
from pathlib import Path

from ..contracts.reports import RunManifest
from .artifact import atomic_write_text


def manifest_path(run_dir: Path) -> Path:
    return Path(run_dir) / "manifest.json"


def save(manifest: RunManifest, run_dir: Path) -> Path:
    p = manifest_path(run_dir)
    atomic_write_text(p, manifest.model_dump_json(indent=2))
    return p


def load(run_dir: Path) -> RunManifest | None:
    p = manifest_path(run_dir)
    if not p.exists():
        return None
    return RunManifest.model_validate(json.loads(p.read_text(encoding="utf-8")))
