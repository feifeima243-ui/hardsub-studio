"""音轨抽取：给 ASR 用的 16k mono WAV。

保留原始音频流不动（混流时直接 copy），这里只产一份"分析用"副本。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from ..errors import ToolchainError


def extract_audio(
    video: str | Path,
    out_wav: str | Path,
    ffmpeg_exe: str | Path,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    timeout: int = 1800,
) -> Path:
    out_wav = Path(out_wav)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(ffmpeg_exe),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(video),
        "-vn",
        "-ac",
        str(channels),
        "-ar",
        str(sample_rate),
        "-c:a",
        "pcm_s16le",
        str(out_wav),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if p.returncode != 0:
        raise ToolchainError(f"抽取音轨失败（{p.returncode}）:\n{p.stderr[:1200]}")
    if not out_wav.exists() or out_wav.stat().st_size == 0:
        raise ToolchainError("抽取音轨后文件为空")
    return out_wav


def probe_audio_duration(wav: str | Path) -> float:
    """WAV 头里的时长（秒）。避免为了一个数字再跑一次 ffprobe。"""
    import wave

    with wave.open(str(wav), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())
