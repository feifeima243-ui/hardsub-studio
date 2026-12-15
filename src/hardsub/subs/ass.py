"""ASS 字幕生成：把 StyleHint（从原字幕像素测出来的样式）映射成 ASS 标签。

M6 的核心逻辑，先做成纯函数，方便单测——不依赖 ffmpeg。

映射要点：
- 颜色：StyleHint 是 ``#RRGGBB``，ASS 用 ``&HBBGGRR&``（**BGR 顺序**，最易错）；
- 字号：ASS 的 Fontsize 是 em 尺寸，中文字形墨迹约 ``0.86 × Fontsize``，
  所以 ``Fontsize ≈ glyph_height_px / 0.86``（M6 会用真实字体度量再校准一次）；
- 位置：用 ``\\pos`` 保留原位置（而不是靠 MarginV 推算），避免字体不同导致漂移；
- 描边/阴影：``Outline`` / ``Shadow`` 直接用测得的像素值（PlayRes = 视频分辨率，1:1 映射）。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..contracts.subtitles import BBox, Segment, StyleHint

# 中文墨迹高度与 em 尺寸的经验比（M6 会按真实字体校准）
INK_RATIO = 0.86


def hex_to_ass_color(color: str, alpha: int = 0) -> str:
    """``#RRGGBB`` → ``&HAABBGGRR``（ASS 是 BGR + Alpha 在前）。"""
    c = color.lstrip("#")
    if len(c) != 6:
        raise ValueError(f"颜色必须是 #RRGGBB: {color!r}")
    r, g, b = c[0:2], c[2:4], c[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def fontsize_from_glyph(glyph_height_px: float) -> int:
    return max(8, int(round(glyph_height_px / INK_RATIO)))


def alignment_from_bbox(bbox: BBox, width: int, height: int) -> int:
    """按 bbox 在画面中的相对位置推 ASS 对齐码（1-3 底 / 4-6 中 / 7-9 顶）。"""
    cy = bbox.cy / max(1, height)
    # ASS 列序：1=左 2=中 3=右
    col = 1 if bbox.cx < width / 3 else (2 if bbox.cx < width * 2 / 3 else 3)
    if cy > 0.66:
        row = 1  # 底部
    elif cy > 0.33:
        row = 4  # 中部
    else:
        row = 7  # 顶部
    return row + (col - 1)


@dataclass
class AssStyle:
    name: str = "Default"
    font_name: str = "Noto Sans CJK SC"
    font_size: int = 34
    primary: str = "&H00FFFFFF"
    outline_color: str = "&H00000000"
    outline: float = 0.0
    shadow: float = 0.0
    align: int = 2
    margin_l: int = 10
    margin_r: int = 10
    margin_v: int = 10
    bold: int = 0

    def to_style_line(self) -> str:
        return (
            f"Style: {self.name},{self.font_name},{self.font_size},{self.primary},&H000000FF,"
            f"{self.outline_color},&H00000000,{self.bold},0,0,0,100,100,0,0,1,"
            f"{self.outline:g},{self.shadow:g},{self.align},{self.margin_l},{self.margin_r},"
            f"{self.margin_v},1"
        )


def style_from_hint(hint: StyleHint | None, *, width: int, height: int, bbox: BBox,
                    font_name: str, bold: bool = False) -> AssStyle:
    if hint is None:
        return AssStyle(font_name=font_name, align=alignment_from_bbox(bbox, width, height))
    return AssStyle(
        font_name=font_name,
        font_size=fontsize_from_glyph(hint.glyph_height_px),
        primary=hex_to_ass_color(hint.text_color),
        outline_color=hex_to_ass_color(hint.outline_color or "#000000"),
        outline=max(0.0, hint.outline_px),
        shadow=max(0.0, hint.shadow_px),
        align=alignment_from_bbox(bbox, width, height),
        bold=1 if bold else 0,
    )


def _ts(sec: float) -> str:
    cs = int(round(max(0.0, sec) * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def build_ass(
    segments: list[Segment],
    *,
    width: int,
    height: int,
    font_name: str,
    hint: StyleHint | None = None,
    bold: bool = False,
) -> str:
    """生成完整 ASS 文本。每条字幕用 ``\\pos`` 锚在 bbox 中心，保留原位置。"""
    # 没有字幕（例如无硬字幕的视频）：仍返回合法的空 ASS（只有样式头、无 Event）
    anchor_bbox = segments[0].bbox if segments else BBox(x=0, y=0, w=1, h=1)
    style = style_from_hint(hint, width=width, height=height, bbox=anchor_bbox, font_name=font_name, bold=bold)
    head = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        style.to_style_line(),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    events = []
    for seg in segments:
        text = seg.render_text.replace("\n", "\\N")
        cx, cy = int(seg.bbox.cx), int(seg.bbox.cy)
        align = alignment_from_bbox(seg.bbox, width, height)
        events.append(
            f"Dialogue: 0,{_ts(seg.start)},{_ts(seg.end)},Default,,0,0,0,,"
            f"{{\\an{align}\\pos({cx},{cy})}}{text}"
        )
    return "\n".join(head + events) + "\n"
