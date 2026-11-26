"""阶段注册表：按里程碑逐步把 Stage 接进来。

``hsr run`` 用的就是这里的 ``build_pipeline``；``hsr stage list`` 也读它。
"""

from __future__ import annotations

from ..config import AppConfig
from ..orchestrator.runner import Pipeline
from .demo import DemoEnrichStage, DemoInputStage, DemoReportStage
from .align import AlignStage
from .asr import AsrStage
from .detect import DetectStage
from .extract import ExtractStage
from .ocr import OcrStage
from .probe import ProbeStage
from .burnin import BurninStage
from .inpaint import InpaintStage
from .mask import MaskStage
from .mux import MuxStage
from .qc import QcStage
from .segment import SegmentStage
from .translate import TranslateStage

# 里程碑 -> 已实现的阶段（M0 只有 probe）
MILESTONE_OF: dict[str, str] = {
    "s00_probe": "M0",
    "s10_extract": "M1",
    "s20_detect": "M2",
    "s30_ocr": "M2",
    "s40_segment": "M2",
    "s50_asr": "M3",
    "s60_align": "M3",
    "s70_translate": "M4",
    "s80_mask": "M5",
    "s90_inpaint": "M5",
    "s100_mux": "M5",
    "s110_burnin": "M6",
    "s120_qc": "M6",
}


def build_pipeline(cfg: AppConfig) -> Pipeline:
    """真实流水线。未实现的阶段不注册，Runner 只跑已注册的拓扑。"""
    pipe = Pipeline()
    pipe.add(ProbeStage())
    pipe.add(ExtractStage())
    pipe.add(DetectStage())
    pipe.add(OcrStage())
    pipe.add(SegmentStage())
    pipe.add(AsrStage())
    pipe.add(AlignStage())
    pipe.add(TranslateStage())
    pipe.add(MaskStage())
    pipe.add(InpaintStage())
    pipe.add(MuxStage())
    pipe.add(BurninStage())
    pipe.add(QcStage())
    return pipe


def build_demo_pipeline(cfg: AppConfig) -> Pipeline:
    return Pipeline([DemoInputStage(), DemoEnrichStage(), DemoReportStage()])


def _all_registered() -> Pipeline:
    return build_pipeline(AppConfig())


def describe() -> list[dict[str, str]]:
    pipe = _all_registered()
    rows = []
    for st in pipe.ordered():
        rows.append(
            {
                "id": st.spec.id,
                "title": st.spec.title,
                "deps": ", ".join(st.spec.deps) or "-",
                "version": st.spec.version,
                "milestone": MILESTONE_OF.get(st.spec.id, "?"),
            }
        )
    return rows
