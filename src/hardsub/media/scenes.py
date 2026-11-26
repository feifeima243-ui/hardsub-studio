"""镜头切分与黑边检测。

M1 用内置的"降采样灰度帧差"检测器，而不是 PySceneDetect：
- 避免在 M1 引入 opencv（M2 才需要）；
- 镜头边界在本工程里只用于**擦除分块**（M5）和耗时告警，不需要毫秒级精度。
M2 拿到真实检测框后，会评估是否换成 PySceneDetect 并对比召回率。
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..contracts.media import Shot
from .reader import sample_frames


@dataclass
class BarInfo:
    top: int = 0
    bottom: int = 0
    left: int = 0
    right: int = 0
    applied: bool = False
    note: str = ""

    def as_dict(self) -> dict:
        return {
            "top": self.top,
            "bottom": self.bottom,
            "left": self.left,
            "right": self.right,
            "applied": self.applied,
            "note": self.note,
        }

    @property
    def crop_size(self) -> tuple[int, int] | None:
        return None if not self.applied else (self.left, self.top)


def _gray(frame_rgb: np.ndarray) -> np.ndarray:
    return frame_rgb.astype(np.float32) @ np.array([0.299, 0.587, 0.114], dtype=np.float32)


def detect_shots(
    video: str | Path,
    duration_s: float,
    *,
    sample_fps: float = 6.0,
    max_dim: int = 320,
    threshold: float = 0.18,
    total_frames: int | None = None,
) -> list[Shot]:
    """返回镜头列表；总是至少 1 个（覆盖全片）。"""
    fps = max(0.5, sample_fps)
    n = max(1, int(duration_s * fps))
    times = [(i + 0.5) / fps for i in range(n)]

    prev: np.ndarray | None = None
    prev_t = 0.0
    prev_idx = 0
    cuts: list[tuple[float, int]] = []

    for fr in sample_frames(str(video), times, max_dim=max_dim):
        g = _gray(fr.rgb)
        if prev is not None:
            if g.shape == prev.shape:
                diff = float(np.abs(g - prev).mean() / 255.0)
                if diff >= threshold:
                    cuts.append((fr.t, fr.index))
        prev, prev_t, prev_idx = g, fr.t, fr.index

    bounds: list[tuple[float, int]] = [(0.0, 0)] + cuts + [(duration_s, 10**9)]
    shots: list[Shot] = []
    for i in range(len(bounds) - 1):
        start, f0 = bounds[i]
        end, f1 = bounds[i + 1]
        if end - start <= 1e-3:
            continue
        last = (total_frames - 1) if total_frames else 10**6
        shots.append(
            Shot(
                index=len(shots),
                start_s=round(start, 3),
                end_s=round(end, 3),
                f0=max(0, min(f0, last)),
                f1=max(0, min(f1, last)),
            )
        )
    if not shots:
        shots = [Shot(index=0, start_s=0.0, end_s=round(duration_s, 3), f0=0, f1=0)]
    return shots


def detect_bars(
    video: str | Path,
    ffmpeg_exe: str | Path,
    *,
    width: int,
    height: int,
    limit_s: float = 120.0,
    dark_luma: float = 26.0,
) -> BarInfo:
    """用 cropdetect 找黑边，再用解码验证边缘是否真的接近全黑。

    验证不通过就 applied=False —— 竖屏短视频常是"米色背景铺满"，cropdetect 会误报。
    """
    cmd = [
        str(ffmpeg_exe),
        "-hide_banner",
        "-loglevel",
        "info",
        "-t",
        str(limit_s),
        "-i",
        str(video),
        "-vf",
        "cropdetect=limit=24:round=2:reset=0",
        "-f",
        "null",
        "-",
    ]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    except subprocess.SubprocessError as exc:
        return BarInfo(note=f"cropdetect 失败: {exc}")

    crops = [ln for ln in p.stderr.splitlines() if "crop=" in ln]
    if not crops:
        return BarInfo(note="cropdetect 无输出")
    last = crops[-1]
    try:
        spec = last.split("crop=")[-1].strip().split()[0]
        cw, ch, cx, cy = (int(v) for v in spec.split(":"))
    except (ValueError, IndexError):
        return BarInfo(note=f"无法解析 cropdetect 输出: {last.strip()[:80]}")

    top, bottom = max(0, cy), max(0, height - (cy + ch))
    left, right = max(0, cx), max(0, width - (cx + cw))
    info = BarInfo(top=top, bottom=bottom, left=left, right=right)

    if top + bottom + left + right == 0:
        info.note = "未检测到黑边"
        return info

    # 验证：边缘条带是否真的暗（只取 3 帧，用 sample_frames 早停）
    from .reader import sample_frames

    probe_times = [limit_s * p for p in (0.2, 0.5, 0.8)]
    dark_flags: list[bool] = []
    for fr in sample_frames(str(video), probe_times, max_dim=None):
        g = _gray(fr.rgb)
        strips = []
        if top:
            strips.append(g[:top, :])
        if bottom:
            strips.append(g[-bottom:, :])
        if left:
            strips.append(g[:, :left])
        if right:
            strips.append(g[:, -right:])
        if strips:
            dark_flags.append(all(float(s.mean()) <= dark_luma for s in strips if s.size))

    if dark_flags and all(dark_flags):
        info.applied = True
        info.note = "黑边已确认并应用"
    else:
        info.applied = False
        info.note = f"cropdetect 报 {top}/{bottom}/{left}/{right}px，但边缘不是暗色，判定为误报，不裁切"
    return info
