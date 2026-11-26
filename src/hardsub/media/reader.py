"""PyAV 解码层：单次顺序解码 + 按时间点采样。

为什么不用 `ffmpeg -vf select` 落 PNG：
- 一次解码可以同时服务"抽帧"和"统计"，不用二次解码；
- 不落中间文件，内存/磁盘可控（本机可用内存只有 ~3.6 GB）；
- 时间戳来自容器，不依赖输出文件名约定。
"""

from __future__ import annotations

import bisect
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import av
import numpy as np

from ..errors import ToolchainError


@dataclass
class Frame:
    index: int
    t: float
    rgb: np.ndarray  # HxWx3 uint8

    @property
    def shape(self) -> tuple[int, int, int]:
        return self.rgb.shape  # type: ignore[return-value]


def _resize(rgb: np.ndarray, max_dim: int | None) -> np.ndarray:
    if not max_dim:
        return rgb
    h, w = rgb.shape[:2]
    scale = max_dim / max(h, w)
    if scale >= 1.0:
        return rgb
    from PIL import Image  # 用 PIL 而不是 cv2：M1 还不需要 opencv

    img = Image.fromarray(rgb).resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.BILINEAR)
    return np.asarray(img, dtype=np.uint8)


def _open(path: str | Path):
    try:
        container = av.open(str(path))
    except Exception as exc:  # noqa: BLE001 - PyAV 抛的异常类型很杂
        raise ToolchainError(f"PyAV 打不开视频: {path}\n{exc}") from exc
    if not container.streams.video:
        container.close()
        raise ToolchainError(f"没有视频流: {path}")
    stream = container.streams.video[0]
    stream.thread_type = "AUTO"
    return container, stream


def iter_frames(
    path: str | Path,
    *,
    start: float = 0.0,
    end: float | None = None,
    max_dim: int | None = None,
    with_index: bool = True,
) -> Iterator[Frame]:
    """顺序解码；[start, end) 秒。

    注意：为了拿到正确的帧号，即使 start>0 也是从文件头解码（seek 在长 GOP 上
    会导致前后漂移）。M1 的视频都在 1 分钟内，这个代价可接受。
    """
    container, stream = _open(path)
    tb = float(stream.time_base) if stream.time_base else 0.0
    idx = 0
    try:
        for frame in container.decode(stream):
            t = float(frame.pts * tb) if (frame.pts is not None and tb) else float(frame.time or 0.0)
            if t < start:
                idx += 1
                continue
            if end is not None and t >= end:
                break
            rgb = frame.to_ndarray(format="rgb24")
            if max_dim:
                rgb = _resize(rgb, max_dim)
            yield Frame(index=idx if with_index else -1, t=t, rgb=rgb)
            idx += 1
    finally:
        container.close()


def frame_times(path: str | Path) -> list[float]:
    """不解码，只读包时间戳。CFR 视频里等价于帧时间轴。"""
    container, stream = _open(path)
    tb = float(stream.time_base) if stream.time_base else 0.0
    times: list[float] = []
    try:
        for packet in container.demux(stream):
            if packet.pts is None or not tb:
                continue
            if packet.size == 0:
                continue
            times.append(float(packet.pts * tb))
    finally:
        container.close()
    return times


def sample_frames(
    path: str | Path,
    times: list[float],
    *,
    max_dim: int | None = None,
) -> Iterator[Frame]:
    """按给定时间点采样：顺序解一遍，每个时间点取"第一个 >= t 的帧"。

    times 必须升序（内部不排序，方便调用方控制语义）。
    """
    if not times:
        return
    container, stream = _open(path)
    tb = float(stream.time_base) if stream.time_base else 0.0
    cursor = 0
    idx = 0
    try:
        for frame in container.decode(stream):
            t = float(frame.pts * tb) if (frame.pts is not None and tb) else float(frame.time or 0.0)
            if cursor >= len(times):
                break
            if t + 1e-6 < times[cursor]:
                idx += 1
                continue
            rgb = frame.to_ndarray(format="rgb24")
            if max_dim:
                rgb = _resize(rgb, max_dim)
            yield Frame(index=idx, t=t, rgb=rgb)
            # 一个采样点只取一帧：跳过后续仍在同一采样窗口内的帧
            while cursor < len(times) and times[cursor] <= t + 1e-6:
                cursor += 1
            idx += 1
    finally:
        container.close()


def snap_times_to_frames(times: list[float], frame_ts: list[float]) -> list[int]:
    """把秒时间点吸附到最近的帧下标。"""
    if not frame_ts:
        return []
    out: list[int] = []
    for t in times:
        pos = bisect.bisect_left(frame_ts, t)
        if pos <= 0:
            out.append(0)
        elif pos >= len(frame_ts):
            out.append(len(frame_ts) - 1)
        else:
            before, after = frame_ts[pos - 1], frame_ts[pos]
            out.append(pos - 1 if (t - before) <= (after - t) else pos)
    return out
