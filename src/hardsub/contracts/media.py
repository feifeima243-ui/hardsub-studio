"""视频/音频元数据契约（S00 probe 的产物）。"""

from __future__ import annotations

from pydantic import Field, field_validator

from .base import Versioned, HsrModel


class Shot(HsrModel):
    """一个镜头（S10 的产物，M1 填充；M0 允许为空）。"""

    index: int = Field(ge=0)
    start_s: float = Field(ge=0.0)
    end_s: float = Field(ge=0.0)
    f0: int = Field(ge=0)
    f1: int = Field(ge=0)

    @field_validator("end_s")
    @classmethod
    def _end_gt_start(cls, v: float, info):
        start = info.data.get("start_s")
        if start is not None and v < start:
            raise ValueError(f"shot end_s({v}) < start_s({start})")
        return v


class VideoStream(HsrModel):
    index: int = 0
    codec_name: str = "unknown"
    profile: str | None = None
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    coded_width: int | None = None
    coded_height: int | None = None
    pix_fmt: str | None = None
    fps: float = Field(gt=0)
    bit_rate: int | None = None
    nb_frames: int | None = None
    duration_s: float | None = None
    color_range: str | None = None
    color_space: str | None = None
    color_transfer: str | None = None
    color_primaries: str | None = None
    time_base: str | None = None


class AudioStream(HsrModel):
    index: int = 0
    codec_name: str = "unknown"
    profile: str | None = None
    sample_rate: int | None = None
    channels: int | None = None
    channel_layout: str | None = None
    bit_rate: int | None = None
    duration_s: float | None = None
    language: str | None = None


class VideoMeta(Versioned):
    """S00 probe 产物。display_* 已考虑 rotate/display-matrix。"""

    path: str
    container: str = "unknown"
    duration_s: float = Field(ge=0.0)
    size_bytes: int = Field(ge=0)
    bit_rate: int | None = None

    video: VideoStream
    audio: AudioStream | None = None
    has_audio: bool = False

    rotation: int = 0
    display_width: int = Field(gt=0)
    display_height: int = Field(gt=0)

    frame_count: int | None = None
    fps: float = Field(gt=0)

    # M1 填充
    shots: list[Shot] | None = None

    # 便于缓存失效：ffprobe 原始输出的哈希
    probe_hash: str | None = None

    @field_validator("rotation")
    @classmethod
    def _rot_norm(cls, v: int) -> int:
        v = int(v) % 360
        if v not in (0, 90, 180, 270):
            raise ValueError(f"unsupported rotation: {v}")
        return v

    @property
    def is_portrait(self) -> bool:
        return self.display_height > self.display_width

    @property
    def duration_hms(self) -> str:
        s = int(round(self.duration_s))
        return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"
