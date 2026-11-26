"""OCR 后端注册表。"""

from __future__ import annotations

from ...config import OcrCfg
from .base import OcrBackend, OcrLine
from .rapidocr import OcrUnavailable, RapidOcrBackend

__all__ = ["OcrBackend", "OcrLine", "RapidOcrBackend", "OcrUnavailable", "build_ocr"]


def build_ocr(cfg: OcrCfg) -> OcrBackend:
    if cfg.backend == "rapidocr":
        return RapidOcrBackend(
            det_limit_side_len=cfg.det_limit_side_len,
            det_limit_type=cfg.det_limit_type,
            use_cls=cfg.use_cls,
            text_score=cfg.min_conf,
            min_box_height=cfg.min_box_height_px,
        )
    raise OcrUnavailable(
        f"OCR 后端 {cfg.backend!r} 尚未实现。M2 支持: rapidocr；paddle 路径按里程碑计划在 M7 评估。"
    )
