"""抽帧策略：粗扫定位候选区间 → 区间内加密。

M1 只提供"计划"能力（纯函数 + 可落盘），真正的检测在 M2。
之所以先把计划和执行分开，是因为 M1 的标定要反复换 fps 做对比。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class SamplePoint:
    t: float
    frame: int


@dataclass
class SamplingPlan:
    coarse_fps: float
    fine_fps: float
    coarse: list[SamplePoint]
    fine: list[SamplePoint]
    windows: list[tuple[float, float]]

    @property
    def total_frames(self) -> int:
        return len(set(p.frame for p in self.fine) | set(p.frame for p in self.coarse))

    def as_dict(self) -> dict:
        return {
            "coarse_fps": self.coarse_fps,
            "fine_fps": self.fine_fps,
            "coarse_count": len(self.coarse),
            "fine_count": len(self.fine),
            "windows": [list(w) for w in self.windows],
            "total_unique_frames": self.total_frames,
            "coarse": [asdict(p) for p in self.coarse],
            "fine": [asdict(p) for p in self.fine],
        }

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return p


def grid_times(duration_s: float, fps: float, *, start: float = 0.0, end: float | None = None) -> list[float]:
    """均匀网格，采样点取每格中点：避免踩在 GOP 边界/转场帧上。"""
    if fps <= 0 or duration_s <= 0:
        return []
    end = duration_s if end is None else min(end, duration_s)
    times: list[float] = []
    i = 0
    while True:
        t = start + (i + 0.5) / fps
        if t >= end:
            break
        times.append(round(t, 4))
        i += 1
    return times


def dense_windows(
    windows: list[tuple[float, float]],
    duration_s: float,
    fine_fps: float,
    *,
    pad_s: float = 0.5,
) -> list[float]:
    """在每个候选区间（前后各 pad）内生成加密采样点，跨区间去重并保序。"""
    out: list[float] = []
    for start, end in windows:
        s = max(0.0, start - pad_s)
        e = min(duration_s, end + pad_s)
        if e <= s:
            continue
        out.extend(grid_times(duration_s, fine_fps, start=s, end=e))
    return sorted(set(out))


def build_plan(
    duration_s: float,
    coarse_fps: float,
    fine_fps: float,
    windows: list[tuple[float, float]] | None = None,
) -> SamplingPlan:
    coarse_t = grid_times(duration_s, coarse_fps)
    windows = windows or []
    fine_t = dense_windows(windows, duration_s, fine_fps) if windows else []
    return SamplingPlan(
        coarse_fps=coarse_fps,
        fine_fps=fine_fps,
        coarse=[SamplePoint(t=t, frame=-1) for t in coarse_t],
        fine=[SamplePoint(t=t, frame=-1) for t in fine_t],
        windows=windows,
    )
