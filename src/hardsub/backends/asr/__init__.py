"""ASR 后端注册表。"""

from __future__ import annotations

from ...config import AsrCfg
from .base import AsrBackend, AsrSegment, AsrWord
from .faster_whisper import AsrUnavailable, FasterWhisperBackend

__all__ = ["AsrBackend", "AsrSegment", "AsrWord", "AsrUnavailable", "build_asr"]


def build_asr(cfg: AsrCfg) -> AsrBackend:
    return FasterWhisperBackend(cfg=cfg)
