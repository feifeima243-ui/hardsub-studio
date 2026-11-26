"""ffprobe -> VideoMeta。

只依赖 ffprobe 的 JSON 输出；解析逻辑纯函数，便于用真实 JSON 做单测（不跑外部程序）。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from ..contracts.media import AudioStream, VideoMeta, VideoStream
from ..errors import ToolchainError


def _rotation_from(stream: dict[str, Any]) -> int:
    """rotation 可能出现在 side_data_list（Display Matrix）或 tags.rotate。"""
    for sd in stream.get("side_data_list", []) or []:
        if "rotation" in sd:
            try:
                return int(round(float(sd["rotation"]))) % 360
            except (TypeError, ValueError):
                pass
    tags = stream.get("tags") or {}
    if "rotate" in tags:
        try:
            return int(round(float(tags["rotate"]))) % 360
        except (TypeError, ValueError):
            pass
    return 0


def _fps(stream: dict[str, Any]) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = stream.get(key)
        if not raw:
            continue
        if "/" in raw:
            num, _, den = raw.partition("/")
            try:
                n, d = float(num), float(den)
                if d > 0 and n > 0:
                    return n / d
            except ValueError:
                continue
        else:
            try:
                v = float(raw)
                if v > 0:
                    return v
            except ValueError:
                continue
    return 0.0


def _int_or_none(value: Any) -> int | None:
    try:
        if value in (None, "", "N/A"):
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _float_or_none(value: Any) -> float | None:
    try:
        if value in (None, "", "N/A"):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_video_meta(raw: dict[str, Any], path: str, probe_hash: str | None = None) -> VideoMeta:
    fmt = raw.get("format") or {}
    streams = raw.get("streams") or []
    vstreams = [s for s in streams if s.get("codec_type") == "video"]
    astreams = [s for s in streams if s.get("codec_type") == "audio"]
    if not vstreams:
        raise ValueError("no video stream")
    vs = vstreams[0]

    rotation = _rotation_from(vs)
    width = int(vs.get("width") or 0)
    height = int(vs.get("height") or 0)
    if width <= 0 or height <= 0:
        raise ValueError(f"invalid video dimensions: {width}x{height}")

    fps = _fps(vs)
    if fps <= 0:
        raise ValueError("cannot determine fps")

    display_w, display_h = (height, width) if rotation in (90, 270) else (width, height)

    video = VideoStream(
        index=int(vs.get("index", 0)),
        codec_name=vs.get("codec_name") or "unknown",
        profile=vs.get("profile"),
        width=width,
        height=height,
        coded_width=_int_or_none(vs.get("coded_width")),
        coded_height=_int_or_none(vs.get("coded_height")),
        pix_fmt=vs.get("pix_fmt"),
        fps=fps,
        bit_rate=_int_or_none(vs.get("bit_rate")),
        nb_frames=_int_or_none(vs.get("nb_frames")),
        duration_s=_float_or_none(vs.get("duration")),
        color_range=vs.get("color_range"),
        color_space=vs.get("color_space"),
        color_transfer=vs.get("color_transfer"),
        color_primaries=vs.get("color_primaries"),
        time_base=vs.get("time_base"),
    )

    audio = None
    if astreams:
        a = astreams[0]
        audio = AudioStream(
            index=int(a.get("index", 0)),
            codec_name=a.get("codec_name") or "unknown",
            profile=a.get("profile"),
            sample_rate=_int_or_none(a.get("sample_rate")),
            channels=_int_or_none(a.get("channels")),
            channel_layout=a.get("channel_layout"),
            bit_rate=_int_or_none(a.get("bit_rate")),
            duration_s=_float_or_none(a.get("duration")),
            language=(a.get("tags") or {}).get("language"),
        )

    duration = _float_or_none(fmt.get("duration"))
    if duration is None:
        duration = video.duration_s or 0.0

    return VideoMeta(
        path=path,
        container=fmt.get("format_name") or "unknown",
        duration_s=float(duration),
        size_bytes=_int_or_none(fmt.get("size")) or Path(path).stat().st_size,
        bit_rate=_int_or_none(fmt.get("bit_rate")),
        video=video,
        audio=audio,
        has_audio=audio is not None,
        rotation=rotation,
        display_width=display_w,
        display_height=display_h,
        frame_count=video.nb_frames,
        fps=fps,
        shots=None,
        probe_hash=probe_hash,
    )


def run_ffprobe(ffprobe_exe: Path, video: Path) -> dict[str, Any]:
    if not video.exists():
        raise ToolchainError(f"视频不存在: {video}")
    cmd = [
        str(ffprobe_exe),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(video),
    ]
    try:
        out = subprocess.run(
            cmd, capture_output=True, timeout=120, encoding="utf-8", errors="replace"
        )
    except OSError as exc:
        raise ToolchainError(f"无法执行 ffprobe: {ffprobe_exe}\n{exc}") from exc
    if out.returncode != 0:
        raise ToolchainError(f"ffprobe 失败（{out.returncode}）:\n{out.stderr[:1500]}")
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError as exc:
        raise ToolchainError(f"ffprobe 输出不是合法 JSON: {exc}") from exc


def probe_video(video: str | Path, ffprobe_exe: str | Path) -> VideoMeta:
    video = Path(video).resolve()
    raw = run_ffprobe(Path(ffprobe_exe), video)
    digest = hashlib.sha256(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest()
    return parse_video_meta(raw, str(video), probe_hash=digest)
