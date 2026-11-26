"""区域轨迹契约（S20 产物）。

字幕候选被聚成"轨迹"：同一条轨迹在一段时间内占同一块空间。
``region_type`` 是 M2 新增的关键字段：
- subtitle：进入翻译与烧录流程；
- title：画面中部的大字标题（如 1.mp4 的"九月生辰石"），只记录 + 告警，
  **不翻译、不烧录、永不判为假阳性**（它是真实文字，不能当背景抹掉）。
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .base import HsrModel, Versioned
from .subtitles import BBox

RegionType = Literal["subtitle", "title"]


class RegionTrack(HsrModel):
    region_id: str = Field(pattern=r"^r\d{2,}$")
    region_type: RegionType = "subtitle"

    bbox: BBox
    """整条轨迹的代表框（逐帧框的中位数）。"""
    median_height: float = Field(gt=0)
    t_start: float = Field(ge=0.0)
    t_end: float = Field(ge=0.0)
    n_frames: int = Field(ge=0)
    coverage: float = Field(ge=0.0, le=1.0)
    """在 [t_start, t_end] 区间的采样帧里，检测到该轨迹的比例。"""
    mean_conf: float = Field(ge=0.0, le=1.0, default=0.0)
    note: str | None = None


class RegionIndex(Versioned):
    video_width: int
    video_height: int
    sample_fps: float
    n_samples: int
    tracks: list[RegionTrack] = Field(default_factory=list)

    def subtitles(self) -> list[RegionTrack]:
        return [t for t in self.tracks if t.region_type == "subtitle"]

    def titles(self) -> list[RegionTrack]:
        return [t for t in self.tracks if t.region_type == "title"]
