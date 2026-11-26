"""产物（artifact）与哈希工具。

缓存正确性完全建立在"内容哈希"上：同一份输入 + 同一份配置 = 同一个指纹 = 可以跳过。
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from ..contracts.reports import ArtifactRecord

_CHUNK = 1 << 20


def sha256_file(path: str | Path, chunk: int = _CHUNK) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def record(key: str, path: Path, root: Path) -> ArtifactRecord:
    path = Path(path)
    return ArtifactRecord(
        key=key,
        rel_path=path.resolve().relative_to(root.resolve()).as_posix(),
        sha256=sha256_file(path),
        bytes=path.stat().st_size,
    )


def fast_unchanged(rec: ArtifactRecord, root: Path) -> bool:
    """快速一致性检查：存在 + 尺寸一致。

    大视频做全量哈希太慢，所以默认用尺寸判断；``hsr run --verify`` 才逐个比对 sha256。
    """
    p = root / rec.rel_path
    try:
        return p.exists() and p.stat().st_size == rec.bytes
    except OSError:
        return False


def strict_unchanged(rec: ArtifactRecord, root: Path) -> bool:
    p = root / rec.rel_path
    return p.exists() and sha256_file(p) == rec.sha256


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(text, encoding=encoding)
    tmp.replace(path)
