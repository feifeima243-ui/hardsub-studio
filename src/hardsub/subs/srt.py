"""SRT 读写。

只做本工程需要的最小集合：解析（容错 BOM/CRLF/缺序号/逗号或点号小数）、生成。
不引入 srt 第三方库——它的解析规则和我们要的"人工标注容错"不一致。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_TIME = re.compile(
    r"(?P<h>\d{1,2}):(?P<m>\d{2}):(?P<s>\d{2})[,.](?P<ms>\d{1,3})"
)
_ARROW = re.compile(r"\s*-->\s*")


@dataclass
class SrtCue:
    index: int
    start: float
    end: float
    text: str

    @property
    def duration(self) -> float:
        return self.end - self.start


def _ts_to_sec(raw: str) -> float:
    m = _TIME.search(raw)
    if not m:
        raise ValueError(f"无法解析时间戳: {raw!r}")
    h, mi, s = int(m.group("h")), int(m.group("m")), int(m.group("s"))
    ms = int(m.group("ms").ljust(3, "0"))
    return h * 3600 + mi * 60 + s + ms / 1000.0


def sec_to_ts(t: float) -> str:
    t = max(0.0, t)
    ms_total = int(round(t * 1000))
    h, rem = divmod(ms_total, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def parse_srt(content: str) -> list[SrtCue]:
    text = content.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", text.strip())
    cues: list[SrtCue] = []
    for i, block in enumerate(blocks):
        lines = [ln for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        # 第一行可能是序号，也可能直接就是时间轴
        time_idx = next((j for j, ln in enumerate(lines) if "-->" in ln), None)
        if time_idx is None:
            continue
        left, _, right = lines[time_idx].partition("-->")
        try:
            start = _ts_to_sec(left)
            end = _ts_to_sec(right)
        except ValueError:
            continue
        body = "\n".join(lines[time_idx + 1 :]).strip()
        cues.append(SrtCue(index=len(cues) + 1, start=start, end=end, text=body))
    return cues


def load_srt(path: str | Path) -> list[SrtCue]:
    p = Path(path)
    return parse_srt(p.read_text(encoding="utf-8-sig", errors="replace"))


def format_srt(cues: list[SrtCue]) -> str:
    out: list[str] = []
    for i, c in enumerate(cues, 1):
        out.append(str(i))
        out.append(f"{sec_to_ts(c.start)} --> {sec_to_ts(c.end)}")
        out.append(c.text)
        out.append("")
    return "\n".join(out)


def save_srt(cues: list[SrtCue], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(format_srt(cues), encoding="utf-8")
    return p
