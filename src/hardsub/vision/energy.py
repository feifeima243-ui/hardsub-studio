"""画面文本能量 E(t) 与事件边界。

用途：把 M2 用采样时刻外推的边界（±0.25s）收紧到**真实帧**。
做法：在候选片段附近逐帧算"文字像素覆盖率"，用双阈值滞回找进出场：

- 进入用高阈值（energy_enter）：防背景纹理误触发；
- 退出用低阈值（energy_exit）：防字幕淡出/压缩噪点导致的中途闪烁。

这不是 OCR，只是像素统计，单帧 ~2ms，逐帧扫也便宜。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..contracts.subtitles import BBox
from ..media.reader import sample_frames
from .textmask import coverage, text_mask


@dataclass
class Boundaries:
    start: float
    end: float
    source: str  # "visual" | "fallback"
    n_frames: int = 0


def _crop(rgb: np.ndarray, bbox: BBox, pad: int = 8) -> np.ndarray | None:
    h, w = rgb.shape[:2]
    x0, y0 = max(0, bbox.x - pad), max(0, bbox.y - pad)
    x1, y1 = min(w, bbox.x2 + pad), min(h, bbox.y2 + pad)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None
    return rgb[y0:y1, x0:x1]


def energy_series(
    video: str | Path,
    bbox: BBox,
    t0: float,
    t1: float,
    *,
    fps: float = 30.0,
    max_frames: int = 600,
) -> tuple[list[float], np.ndarray]:
    """返回 (时间戳, 覆盖率)。跨度太大时自动降采样，防止长片段拖垮。"""
    t0, t1 = max(0.0, t0), max(0.0, t1)
    if t1 <= t0:
        return [], np.array([])
    n = int((t1 - t0) * fps) + 1
    step = max(1, n // max_frames)
    times = [t0 + i / fps for i in range(0, n, step)]
    ts: list[float] = []
    vals: list[float] = []
    for fr in sample_frames(str(video), times):
        patch = _crop(fr.rgb, bbox)
        ts.append(fr.t)
        vals.append(coverage(text_mask(patch)) if patch is not None else 0.0)
    return ts, np.array(vals, dtype=np.float32)


def find_boundaries(
    video: str | Path,
    bbox: BBox,
    t_start: float,
    t_end: float,
    *,
    enter: float = 0.010,
    exit_: float = 0.004,
    fps: float = 30.0,
    pad_s: float = 0.6,
) -> Boundaries:
    """在 [t_start-pad, t_end+pad] 内找文字出现/消失的帧边界（不要求明确间隙）。"""
    ts, vals = energy_series(video, bbox, t_start - pad_s, t_end + pad_s, fps=fps)
    if not ts:
        return Boundaries(t_start, t_end, "fallback", 0)

    on = np.where(vals >= enter)[0]
    if len(on) == 0:
        return Boundaries(t_start, t_end, "fallback", len(ts))

    first = int(on[0])
    last = int(on[-1])
    while first > 0 and vals[first - 1] >= exit_:
        first -= 1
    while last + 1 < len(vals) and vals[last + 1] >= exit_:
        last += 1

    start = max(0.0, ts[first])
    end = ts[last]
    if end <= start:
        return Boundaries(t_start, t_end, "fallback", len(ts))
    return Boundaries(round(start, 3), round(end, 3), "visual", len(ts))


def masks_in_window(
    video: str | Path,
    bbox: BBox,
    t0: float,
    t1: float,
    *,
    fps: float = 30.0,
    max_frames: int = 240,
) -> tuple[list[float], list[np.ndarray]]:
    """窗口内逐帧的文字掩膜（bool 数组），用于"换行帧"检测。"""
    t0, t1 = max(0.0, t0), max(0.0, t1)
    if t1 <= t0:
        return [], []
    n = int((t1 - t0) * fps) + 1
    step = max(1, n // max_frames)
    times = [t0 + i / fps for i in range(0, n, step)]
    ts: list[float] = []
    masks: list[np.ndarray] = []
    for fr in sample_frames(str(video), times):
        patch = _crop(fr.rgb, bbox)
        if patch is None:
            continue
        ts.append(fr.t)
        masks.append(text_mask(patch))
    return ts, masks


def _xor_ratio(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape:
        return 1.0
    union = np.logical_or(a, b).sum()
    if union == 0:
        return 0.0
    return float(np.logical_xor(a, b).sum() / union)


def transition_in_window(
    video: str | Path,
    bbox: BBox,
    *,
    center: float,
    half_window: float = 0.6,
    fps: float = 30.0,
    min_change: float = 0.28,
) -> tuple[float | None, float]:
    """在 center±half_window 内找"文字内容发生最大变化"的那一帧。

    这是 M3 修边界的关键：背靠背字幕的**覆盖率始终很高**，用进出阈值根本分不开，
    但"上一句"和"下一句"的字形样式不同，换行帧的掩膜 XOR 会突然变大。
    返回 (换行帧时间 | None, 该帧的 XOR 强度)。
    """
    ts, masks = masks_in_window(video, bbox, center - half_window, center + half_window, fps=fps)
    if len(masks) < 2:
        return None, 0.0
    # 只取"最大变化"会被窗口内更远的换行抢走：按距离加权，近处变化优先
    sigma = max(0.08, half_window * 0.5)
    best_i, best_score, best_d = 0, -1.0, 0.0
    for i in range(1, len(masks)):
        d = _xor_ratio(masks[i - 1], masks[i])
        w = math.exp(-0.5 * ((ts[i] - center) / sigma) ** 2)
        score = d * w
        if score > best_score:
            best_i, best_score, best_d = i, score, d
    if best_d < min_change:
        return None, best_d
    return float(ts[best_i]), best_d


def segment_reference(
    video: str | Path,
    bbox: BBox,
    start: float,
    end: float,
    *,
    fps: float = 30.0,
    n: int = 5,
) -> np.ndarray | None:
    """取片段稳定期的"参考掩膜"（中段若干帧的多数投票）。

    M3-v4 的核心：不做裸面积，而是拿"这一条字幕自己的形状"当参照。
    背靠背换行时裸面积不会掉（上一句的字还在），但"像不像这一条"会掉。
    """
    dur = end - start
    if dur <= 0.1:
        t0, t1 = start, end
    else:
        t0, t1 = start + 0.25 * dur, end - 0.25 * dur
    if t1 <= t0:
        return None
    ts, masks = masks_in_window(video, bbox, t0, t1, fps=min(fps, max(4.0, n / max(1e-3, t1 - t0))), max_frames=32)
    if not masks:
        return None
    stacked = np.stack(masks, axis=0)
    return (stacked.mean(axis=0) >= 0.5)


def presence_boundaries(
    video: str | Path,
    bbox: BBox,
    ref: np.ndarray,
    *,
    window: tuple[float, float],
    start_hint: float,
    end_hint: float,
    threshold: float = 0.25,
    fps: float = 30.0,
    min_run: int = 2,
    search_before: float = 0.7,
    search_after: float = 0.7,
) -> tuple[float | None, float | None, dict]:
    """用"参考掩膜存在度"找 start/end：存在度 = 参考笔画被覆盖的比例。

    语义对齐人工标注："可见"= 这条字幕的字形已经占到稳态的 threshold 以上。
    返回 (start, end, 诊断信息)；找不到的一侧为 None。
    """
    ref_sum = int(ref.sum())
    if ref_sum == 0:
        return None, None, {"reason": "empty_ref"}
    ts, masks = masks_in_window(video, bbox, window[0], window[1], fps=fps, max_frames=400)
    if len(masks) < 3:
        return None, None, {"reason": "too_few_frames"}

    pres = np.array([float(np.logical_and(m, ref).sum()) / ref_sum for m in masks], dtype=np.float32)
    above = pres >= threshold

    # start：只在 start_hint 附近找，且要求连续 min_run 帧
    lo = start_hint - search_before
    hi = start_hint + search_after
    start_idx = None
    for i in range(len(ts)):
        if not (lo <= ts[i] <= hi):
            continue
        if above[i] and above[i : i + min_run].all() and len(above[i : i + min_run]) == min_run:
            start_idx = i
            break
    # end：反向找，最后一个连续 min_run 帧以上的起点位置 → 取该 run 的最后一帧
    lo_e = end_hint - search_after
    hi_e = end_hint + search_before
    end_idx = None
    for i in range(len(ts) - 1, -1, -1):
        if not (lo_e <= ts[i] <= hi_e):
            continue
        if above[i] and above[max(0, i - min_run + 1) : i + 1].all():
            end_idx = i
            break

    start = ts[start_idx] if start_idx is not None else None
    end = ts[end_idx] if end_idx is not None else None
    if start is not None and end is not None and end <= start:
        return None, None, {"reason": "inverted"}
    return (
        start,
        end,
        {
            "presence_max": round(float(pres.max()), 3),
            "presence_at_hint": round(float(pres[int(np.argmin(np.abs(np.array(ts) - start_hint)))]), 3),
            "threshold": threshold,
        },
    )


def refine_boundary(
    video: str | Path,
    bbox: BBox,
    *,
    window: tuple[float, float],
    enter: float = 0.010,
    exit_: float = 0.004,
    fps: float = 30.0,
    max_frames: int = 300,
) -> Boundaries | None:
    """严格版边界精修：**只有看到明确间隙才采纳**。

    与 ``find_boundaries`` 的区别（M3 验收修复的核心）：
    - 窗口由调用方按"邻居中点"截断，物理上不可能跨到相邻字幕；
    - 要求 on-set 之前、off-set 之后都出现过 < exit 的帧，否则说明这条字幕在
      窗口两端都是"还在"的状态（背靠背字幕），此时任何"边界"都是猜测 → 返回 None，
      让调用方保留 M2 外推值。这样宁可不动，也不引入 0.3~0.4s 的链式漂移。
    """
    ts, vals = energy_series(video, bbox, window[0], window[1], fps=fps, max_frames=max_frames)
    if len(ts) < 3:
        return None

    above = vals >= enter
    below_exit = vals < exit_
    idx = np.where(above)[0]
    if len(idx) == 0:
        return None

    first, last = int(idx[0]), int(idx[-1])
    # 明确间隙：起点前有"空"、终点后有"空"
    if not below_exit[:first].any():
        return None
    if not below_exit[last + 1 :].any():
        return None

    while first > 0 and vals[first - 1] >= exit_:
        first -= 1
    while last + 1 < len(vals) and vals[last + 1] >= exit_:
        last += 1

    start, end = float(ts[first]), float(ts[last])
    if end <= start:
        return None
    return Boundaries(round(start, 3), round(end, 3), "visual", len(ts))
