"""ASR 后端协议与实现。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass
class AsrWord:
    w: str
    start: float
    end: float
    prob: float = 1.0

    def as_dict(self) -> dict:
        return {"w": self.w, "s": round(self.start, 3), "e": round(self.end, 3), "p": round(self.prob, 3)}


@dataclass
class AsrSegment:
    start: float
    end: float
    text: str
    words: list[AsrWord]

    def as_dict(self) -> dict:
        return {
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "text": self.text,
            "words": [w.as_dict() for w in self.words],
        }


class AsrBackend(Protocol):
    name: str

    def transcribe(self, wav_path: str) -> tuple[list[AsrSegment], dict]:
        """返回 (段列表, 元信息/耗时)。"""
