"""OCR 后端协议。

拆成 ``detect`` / ``recognize`` / ``run`` 三个能力，而不是只给一个 ``run``：
- S20 只要框（det-only），不需要识别；
- S30 在"文本没变"的帧上直接跳过，只对变化帧跑 ``run``；
- 将来融合英文 rec 模型时，也是"同一批框、两套 rec"。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import numpy as np

from ...contracts.subtitles import BBox


@dataclass
class OcrLine:
    bbox: BBox
    text: str
    conf: float
    poly: list[tuple[float, float]] | None = None

    def as_dict(self) -> dict:
        return {
            "bbox": [self.bbox.x, self.bbox.y, self.bbox.w, self.bbox.h],
            "text": self.text,
            "conf": round(self.conf, 4),
            "poly": self.poly,
        }


@runtime_checkable
class OcrBackend(Protocol):
    name: str

    def detect(self, rgb: np.ndarray) -> list[BBox]:
        """只返回文本框。"""

    def run(self, rgb: np.ndarray) -> list[OcrLine]:
        """检测 + 识别。"""

    def close(self) -> None: ...
