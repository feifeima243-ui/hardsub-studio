"""文字渲染：PIL 光栅化的公共实现。

为什么不是 ffmpeg drawtext（M1 实验已证）：
- 不指定字体时 drawtext 会打印 `Fontconfig error` 但 **rc=0 继续出图**（静默回退），
  这种"看起来成功、其实字体错了"的失败模式最难查；
- fontfile 的 Windows 路径要写成 `'C\\:/Windows/Fonts/x.ttc'`（引号 + 转义冒号），
  拼错就是 filtergraph 解析错误，错误信息远离真正原因；
- 更重要的是：M6 需要**按实测字宽断行 / 精确对齐基线**，drawtext 给不了这些量。

所以：make_sample（M1）与 pil_raster 烧录后端（M6）共用本模块，一套度量一套渲染。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

RGB = tuple[int, int, int]

_CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_TOKEN_RE = re.compile(rf"[A-Za-z0-9][A-Za-z0-9'’.,!?;:%$€¥-]*|\s+|.")


@dataclass
class TextStyle:
    font_path: str | Path
    font_size: int
    fill: RGB = (255, 255, 255)
    stroke_width: int = 0
    stroke_fill: RGB = (0, 0, 0)
    shadow_offset: tuple[int, int] = (0, 0)
    shadow_blur: float = 0.0
    shadow_color: RGB = (0, 0, 0)
    shadow_alpha: int = 150
    line_spacing: float = 1.18

    def with_size(self, size: int) -> "TextStyle":
        from dataclasses import replace

        return replace(self, font_size=int(size))


@lru_cache(maxsize=32)
def load_font(path: str, size: int) -> ImageFont.FreeTypeFont:
    """加载字体。msyh.ttc 这类集合需要 index，默认取 0。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"字体文件不存在: {p}")
    return ImageFont.truetype(str(p), size=size, index=0)


def font_for(style: TextStyle) -> ImageFont.FreeTypeFont:
    return load_font(str(Path(style.font_path)), style.font_size)


def ink_bbox(font: ImageFont.FreeTypeFont, text: str = "国Ag") -> tuple[int, int, int, int]:
    """文字实际墨迹包围盒（相对绘制原点）。用于量"字高"，而不是行高。"""
    return font.getbbox(text)


def ink_height(font: ImageFont.FreeTypeFont, text: str = "国Ag") -> int:
    l, t, r, b = ink_bbox(font, text)
    return max(1, b - t)


def measured_width(font: ImageFont.FreeTypeFont, text: str) -> float:
    try:
        return float(font.getlength(text))
    except AttributeError:  # Pillow < 8
        return float(font.getsize(text)[0])


def tokenize(text: str) -> list[str]:
    """CJK 逐字可断，拉丁按词断。"""
    return [t for t in _TOKEN_RE.findall(text) if t]


def wrap_text(font: ImageFont.FreeTypeFont, text: str, max_width: int | float) -> list[str]:
    """按**实测字宽**断行。中英混排时优先在空格处断，CJK 任意处可断。"""
    if max_width <= 0:
        return [text]
    lines: list[str] = []
    cur = ""
    for tok in tokenize(text):
        cand = cur + tok
        if not cur or measured_width(font, cand) <= max_width:
            cur = cand
            continue
        if tok.isspace():
            lines.append(cur.rstrip())
            cur = ""
            continue
        lines.append(cur.rstrip())
        cur = tok.lstrip()
        # 单个 token 本身就超宽（超长英文单词）：硬切
        while measured_width(font, cur) > max_width and len(cur) > 1:
            cut = len(cur)
            while cut > 1 and measured_width(font, cur[:cut]) > max_width:
                cut -= 1
            lines.append(cur[:cut])
            cur = cur[cut:]
    if cur.strip():
        lines.append(cur.rstrip())
    return lines or [""]


def render_block(
    text: str,
    style: TextStyle,
    *,
    max_width: int | None = None,
    align: str = "center",
) -> Image.Image:
    """渲染一段（可多行）文字，返回 RGBA 图层，尺寸已含描边/阴影留白。"""
    font = font_for(style)
    lines = wrap_text(font, text, max_width) if max_width else text.split("\n")

    pad = int(style.stroke_width + style.shadow_blur * 2 + max(abs(v) for v in style.shadow_offset) + 4)
    line_h = int(round(ink_height(font) * style.line_spacing))
    widths = [measured_width(font, ln) for ln in lines]
    block_w = int(max(widths) + 0.5) if widths else 1
    block_h = line_h * len(lines)

    canvas = Image.new("RGBA", (block_w + 2 * pad, block_h + 2 * pad), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    for i, line in enumerate(lines):
        w = measured_width(font, line)
        if align == "center":
            x = pad + (block_w - w) / 2
        elif align == "right":
            x = pad + (block_w - w)
        else:
            x = pad
        y = pad + i * line_h
        draw.text(
            (x, y),
            line,
            font=font,
            fill=(*style.fill, 255),
            stroke_width=style.stroke_width,
            stroke_fill=(*style.stroke_fill, 255) if style.stroke_width else None,
        )

    if style.shadow_blur > 0 or style.shadow_offset != (0, 0):
        shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(shadow)
        for i, line in enumerate(lines):
            w = measured_width(font, line)
            x = pad + ((block_w - w) / 2 if align == "center" else 0)
            y = pad + i * line_h
            sdraw.text(
                (x, y),
                line,
                font=font,
                fill=(*style.shadow_color, style.shadow_alpha),
                stroke_width=style.stroke_width,
                stroke_fill=(*style.shadow_color, style.shadow_alpha),
            )
        if style.shadow_blur > 0:
            shadow = shadow.filter(ImageFilter.GaussianBlur(style.shadow_blur))
        canvas.alpha_composite(shadow, dest=(style.shadow_offset[0], style.shadow_offset[1]))

    return canvas


def paste_block(
    frame_rgb: np.ndarray,
    block: Image.Image,
    *,
    center_x: int | None = None,
    baseline_y: int | None = None,
    top_left: tuple[int, int] | None = None,
) -> np.ndarray:
    """把文字图层合成到 RGB 帧上；返回新数组（不改原数组）。

    三选一的定位方式：``top_left``（左上角）> ``center_x``+``baseline_y``（居中/基线）> 画面正中。
    """
    base = Image.fromarray(frame_rgb).convert("RGBA")
    if top_left is not None:
        x, y = int(top_left[0]), int(top_left[1])
    else:
        x = (base.width - block.width) // 2 if center_x is None else int(center_x - block.width / 2)
        y = (base.height - block.height) // 2 if baseline_y is None else int(baseline_y - block.height / 2)
    x = max(0, min(x, base.width - 1))
    y = max(0, min(y, base.height - 1))
    base.alpha_composite(block.convert("RGBA"), dest=(x, y))
    return np.asarray(base.convert("RGB"), dtype=np.uint8)


def default_cjk_font() -> Path:
    """找一个本机可用的中文字体（只用于**合成测试片**，不会打包分发）。"""
    candidates = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
        r"C:\Windows\Fonts\Deng.ttf",
    ]
    for c in candidates:
        if Path(c).exists():
            return Path(c)
    raise FileNotFoundError("本机找不到中文字体；请用 --font 指定一个 .ttf/.ttc/.otf")
