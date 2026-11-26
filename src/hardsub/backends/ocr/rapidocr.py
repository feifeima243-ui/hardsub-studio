"""RapidOCR（ONNX Runtime / CPU）后端。

M2 实测结论（写入交付报告，也是这里的默认参数依据）：
- rapidocr-onnxruntime 1.4.4 + onnxruntime 1.32.0，模型为 PP-OCRv4 mobile（det 4.7MB / rec 10.9MB）；
- 单帧 det ≈ 130~165ms，det+rec ≈ 150~240ms；
- **降低输入尺寸不能加速**：rapidocr 默认 ``limit_type=min``，会把小图放大到 ``limit_side_len``，
  所以 720x1280、540x960、360x640 的 det 耗时几乎一样；
- ``intra_op_num_threads`` 调 8/16 也基本无变化 → 本机 ORT 已接近上限。

因此 M2 的省时策略不是"调模型"，而是**少跑**：变更驱动 OCR（见 stages/ocr.py）。
"""

from __future__ import annotations

import importlib.metadata as md
from dataclasses import dataclass, field

import numpy as np

from ...contracts.subtitles import BBox
from ...errors import HsrError
from .base import OcrLine


class OcrUnavailable(HsrError):
    exit_code = 8


@dataclass
class RapidOcrBackend:
    det_limit_side_len: int = 736
    det_limit_type: str = "max"
    use_cls: bool = False
    text_score: float = 0.5
    min_box_height: int = 8
    _engine: object | None = field(default=None, init=False, repr=False)
    versions: dict[str, str] = field(default_factory=dict, init=False)

    name = "rapidocr"

    def __post_init__(self) -> None:
        try:
            from rapidocr_onnxruntime import RapidOCR  # noqa: PLC0415
        except ImportError as exc:  # pragma: no cover - 取决于环境
            raise OcrUnavailable(
                "缺少 OCR 依赖。安装：\n  .venv\\Scripts\\python.exe -m pip install rapidocr-onnxruntime onnxruntime"
            ) from exc

        import onnxruntime as ort  # noqa: PLC0415

        providers = ort.get_available_providers()
        self.versions = {
            "rapidocr_onnxruntime": md.version("rapidocr-onnxruntime"),
            "onnxruntime": ort.__version__,
            "numpy": np.__version__,
            "providers": ",".join(providers),
        }
        if "CPUExecutionProvider" not in providers:
            raise OcrUnavailable(f"onnxruntime 没有 CPUExecutionProvider（可用: {providers}）")

        self._engine = RapidOCR(
            det_limit_side_len=self.det_limit_side_len,
            det_limit_type=self.det_limit_type,
            use_cls=self.use_cls,
            text_score=self.text_score,
        )

    # ------------------------------------------------------------------ api

    def detect(self, rgb: np.ndarray) -> list[BBox]:
        assert self._engine is not None
        out = self._engine.text_det(rgb)  # type: ignore[attr-defined]
        boxes = out[0] if isinstance(out, tuple) else out
        if boxes is None:
            return []
        # text_det 返回 numpy.ndarray(N,4,2)；不能写 `boxes or []`，ndarray 的真值是歧义的
        polys = boxes if isinstance(boxes, list) else [b for b in boxes]
        return [b for b in (self._to_bbox(poly) for poly in polys) if b is not None]

    def run(self, rgb: np.ndarray) -> list[OcrLine]:
        assert self._engine is not None
        res, _elapse = self._engine(rgb)  # type: ignore[operator]
        lines: list[OcrLine] = []
        for item in res or []:
            poly, text, score = item
            bbox = self._to_bbox(poly)
            if bbox is None or not text.strip():
                continue
            lines.append(
                OcrLine(
                    bbox=bbox,
                    text=text.strip(),
                    conf=float(score),
                    poly=[(float(p[0]), float(p[1])) for p in poly],
                )
            )
        return lines

    def close(self) -> None:
        self._engine = None

    # ------------------------------------------------------------------ helpers

    def _to_bbox(self, poly) -> BBox | None:
        xs = [float(p[0]) for p in poly]
        ys = [float(p[1]) for p in poly]
        x0, y0 = max(0, int(min(xs))), max(0, int(min(ys)))
        w, h = int(max(xs) - min(xs)), int(max(ys) - min(ys))
        if w <= 1 or h < self.min_box_height:
            return None
        return BBox(x=x0, y=y0, w=w, h=h)
