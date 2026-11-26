"""生成应用图标：白色圆角底板 + 极简"胶带卷"字形 + 底部深色指示器。

为什么用代码生成而不是塞一张手绘图：
- 可复现、可改色、可出多尺寸 ICO；
- 4× 超采样再缩小，边缘抗锯齿比直接画 32px 干净得多。

产出：
    src/hardsub/ui/desktop/assets/logo.png   (512×512, 运行时窗口图标)
    src/hardsub/ui/desktop/assets/logo_64.png
    packaging/logo.ico                       (多尺寸, 打包用)
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

SS = 4                     # 超采样倍数
TILE = 512                 # 最终尺寸
INK = (24, 28, 33, 255)    # 深石墨（与 BRAND_COLOR #24292F 一致）
WHITE = (255, 255, 255, 255)


def _rounded_tile(size: int) -> Image.Image:
    """白色圆角底板 + 轻微投影。"""
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    radius = int(size * 0.19)
    inset = int(size * 0.055)

    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle(
        [inset, inset + int(size * 0.012), size - inset, size - inset + int(size * 0.012)],
        radius=radius,
        fill=(20, 22, 26, 90),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius * 0.35))
    canvas.alpha_composite(shadow)

    tile = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    td = ImageDraw.Draw(tile)
    td.rounded_rectangle([inset, inset, size - inset, size - inset], radius=radius, fill=WHITE)
    canvas.alpha_composite(tile)
    return canvas, inset, radius


def _draw_tape_roll(img: Image.Image, cx: int, cy: int, r_out: int, r_in: int) -> None:
    """极简胶带卷：外环 + 内孔 + 右下方一段"撕开的尾巴"。"""
    d = ImageDraw.Draw(img)
    # 外环
    d.ellipse([cx - r_out, cy - r_out, cx + r_out, cy + r_out], fill=INK)
    # 内孔（挖空）
    d.ellipse([cx - r_in, cy - r_in, cx + r_in, cy + r_in], fill=(255, 255, 255, 0))
    # 尾巴：从右下切出一个小矩形，模拟胶带拉开
    w = int(r_out * 0.26)
    d.rounded_rectangle(
        [cx + int(r_out * 0.55), cy + int(r_out * 0.72), cx + int(r_out * 1.35), cy + int(r_out * 0.72) + w],
        radius=w // 2,
        fill=INK,
    )


def build(size: int) -> Image.Image:
    big = size * SS
    canvas, inset, radius = _rounded_tile(big)

    glyph_cx = big // 2
    glyph_cy = int(big * 0.455)
    r_out = int(big * 0.255)
    r_in = int(r_out * 0.46)
    _draw_tape_roll(canvas, glyph_cx, glyph_cy, r_out, r_in)

    # 底部活跃指示器（小圆角条）
    bar_w = int(big * 0.16)
    bar_h = int(big * 0.045)
    bar_y = int(big * 0.845)
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle(
        [glyph_cx - bar_w // 2, bar_y - bar_h // 2, glyph_cx + bar_w // 2, bar_y + bar_h // 2],
        radius=bar_h // 2,
        fill=INK,
    )

    return canvas.resize((size, size), Image.LANCZOS)


def main() -> None:
    pkg = Path(__file__).resolve().parents[1] / "src" / "hardsub" / "ui" / "desktop" / "assets"
    pkg.mkdir(parents=True, exist_ok=True)

    logo = build(TILE)
    logo.save(pkg / "logo.png")
    build(64).save(pkg / "logo_64.png")
    build(128).save(pkg / "logo_128.png")

    ico_path = Path(__file__).resolve().parents[1] / "packaging" / "logo.ico"
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    logo.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"logo.png  -> {pkg / 'logo.png'}")
    print(f"logo.ico  -> {ico_path}")


if __name__ == "__main__":
    main()
