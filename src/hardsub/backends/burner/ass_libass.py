"""ASS + libass 烧录后端。

M2 先只做**字体加载断言**（不烧完整视频）——因为 M1 实验证明了最危险的失败模式：
字体找不到时 libass 静默回退 Arial，rc=0、无 warning，只在 ``-loglevel verbose`` 的
``fontselect:`` 行里能看出来。

用法（M6 烧录前必调）：
    res = check_font_selection(ffmpeg, ass_path, "Noto Serif CJK SC", fontsdir)
    if not res.ok: raise FontNotLoadedError(...)
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ...errors import HsrError

FONTSELECT_RE = re.compile(r"fontselect: \((?P<req>.+?),\s*(?P<weight>\d+),\s*(?P<flags>\d+)\)\s*->\s*(?P<resolved>.+?)\s*$")

_STYLE_SUFFIXES = (
    "regular", "bold", "italic", "oblique", "light", "medium", "semibold",
    "extrabold", "black", "thin", "book", "roman", "psmt", "mt",
)


class FontNotLoadedError(HsrError):
    exit_code = 9


@dataclass
class FontMatch:
    requested: str
    resolved_family: str
    resolved_raw: str

    @property
    def raw(self) -> str:
        return f"{self.requested} -> {self.resolved_family}"


@dataclass
class FontCheckResult:
    ok: bool
    requested: str
    matches: list[FontMatch] = field(default_factory=list)
    log_path: str | None = None
    detail: str = ""


def normalize_family(name: str) -> str:
    """归一化字体族名：小写、去掉空格/连字符/下划线、去掉通用字重与后缀。

    只去"样式后缀"，不去 sans/serif 这类**有语义**的词——否则 Noto Sans 和 Noto Serif 会被判成同一族。
    """
    s = re.sub(r"[^0-9a-z]", "", name.lower())
    changed = True
    while changed:
        changed = False
        for suf in _STYLE_SUFFIXES:
            if s.endswith(suf) and len(s) > len(suf) + 2:
                s = s[: -len(suf)]
                changed = True
    return s


def parse_fontselect(log: str) -> list[FontMatch]:
    out: list[FontMatch] = []
    for line in log.splitlines():
        m = FONTSELECT_RE.search(line)
        if not m:
            continue
        resolved = m.group("resolved").split(",")[0].strip()
        out.append(FontMatch(requested=m.group("req").strip(), resolved_family=resolved, resolved_raw=m.group("resolved").strip()))
    return out


def build_probe_ass(text: str, family: str, *, width: int = 640, height: int = 200, fontsize: int = 64) -> str:
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{family},{fontsize},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:00.50,Default,,0,0,0,,{text}
"""


def check_font_selection(
    ffmpeg_exe: str | Path,
    ass_path: str | Path,
    family: str,
    *,
    fontsdir: str | Path | None = None,
    keep_log: str | Path | None = None,
    timeout: int = 120,
) -> FontCheckResult:
    """跑一次空渲染，解析 ``fontselect:`` 判断字体是否真的被加载。"""
    ass_esc = str(Path(ass_path)).replace("\\", "/").replace(":", "\\:")
    vf = f"ass='{ass_esc}'"
    if fontsdir:
        d_esc = str(Path(fontsdir)).replace("\\", "/").replace(":", "\\:")
        vf += f":fontsdir='{d_esc}'"

    cmd = [
        str(ffmpeg_exe), "-hide_banner", "-loglevel", "verbose", "-nostdin",
        "-f", "lavfi", "-i", "color=c=black:s=640x200:d=0.2",
        "-vf", vf, "-frames:v", "1", "-f", "null", "-",
    ]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise FontNotLoadedError(f"字体探测无法执行 ffmpeg: {exc}") from exc

    log = p.stderr or ""
    if keep_log:
        Path(keep_log).parent.mkdir(parents=True, exist_ok=True)
        Path(keep_log).write_text(log, encoding="utf-8")

    matches = parse_fontselect(log)
    want = normalize_family(family)
    for m in matches:
        if normalize_family(m.resolved_family) == want or want in normalize_family(m.resolved_family):
            return FontCheckResult(ok=True, requested=family, matches=matches, log_path=str(keep_log) if keep_log else None)

    got = ", ".join(sorted({m.resolved_family for m in matches})) or "（没有 fontselect 记录）"
    return FontCheckResult(
        ok=False,
        requested=family,
        matches=matches,
        log_path=str(keep_log) if keep_log else None,
        detail=f"请求字体 {family!r}，libass 实际用了 {got}。这就是静默回退：rc={p.returncode}，无报错。",
    )


def assert_font_loaded(
    ffmpeg_exe: str | Path,
    family: str,
    *,
    fontsdir: str | Path | None = None,
) -> FontCheckResult:
    """自包含版：自己造一段 ASS 做探测，用于 doctor / 烧录前自检。"""
    with tempfile.TemporaryDirectory(prefix="hsr_font_") as td:
        ass = Path(td) / "probe.ass"
        ass.write_text(build_probe_ass("ABCabc123 测试", family), encoding="utf-8")
        res = check_font_selection(ffmpeg_exe, ass, family, fontsdir=fontsdir, keep_log=Path(td) / "probe.log")
    if not res.ok:
        raise FontNotLoadedError(res.detail)
    return res
