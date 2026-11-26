"""合成测试样本：在没有版权素材的情况下稳定复现"硬字幕视频"。

为什么不用 ffmpeg drawtext（M1 实验结论见 .scratch/exp）：
- 不指定字体时 drawtext 会打印 Fontconfig error 但 rc=0 继续出图（静默回退）；
- fontfile 的 Windows 路径必须写成 `'C\\:/Windows/Fonts/x.ttc'`（引号+转义冒号），
  写错报的是 filtergraph 解析错误，离真正原因很远；
- 本工具后面要按实测字宽断行、精确对齐基线，drawtext 给不了这些量。

所以用 PIL 画帧、rawvideo 管道喂给 ffmpeg 编码。渲染函数与 M6 的 pil_raster 后端共用
``hardsub.subs.raster``，一份代码两处受益。

用法：
    python tools/make_sample.py --out .scratch/samples/basic.mp4 --variant basic
    python tools/make_sample.py --out .scratch/samples/fast.mp4 --variant fast
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hardsub.subs.raster import TextStyle, default_cjk_font, load_font, paste_block, render_block  # noqa: E402

LINES = [
    "九月生辰石是蓝宝石",
    "这抹蓝不随波逐流",
    "适合每一个认真生活的人",
    "石榴石是一个非常完美的宝石吗",
    "细节做工决定质感上限",
    "今天讲讲挑选方法",
]
FAST_LINES = [
    "一二三四五六",
    "七八九十甲乙",
    "丙丁戊己庚辛",
    "子丑寅卯辰巳",
    "午未申酉戌亥",
    "天地玄黄宇宙",
    "洪荒日月盈昃",
    "辰宿列张寒来",
    "暑往秋收冬藏",
    "闰余成岁律吕",
    "云腾致雨露结",
    "为霜金生丽水",
    "玉出昆冈剑号",
    "巨阙珠称夜光",
]

# 纯英文：用于验证 en→zh 反向翻译（字号/字体/对齐）
EN_LINES = [
    "This garnet is a perfect gem",
    "The color is deep and clear",
    "It costs far less than rubies",
    "Clarity and fire match my taste",
    "Red shows wealth and taste",
    "Only pros know the difference",
    "Garnets also come in purple",
    "Vintage full setting craftsmanship",
    "Anyone can afford one",
    "Which one do you like best",
]

# 中英混排：用于验证 OCR 的英文 CER（M2 交付项④）
MIXED_LINES = [
    "这是 Mixed Line 2026 测试",
    "价格 Price 1280 RMB 起",
    "Blue Sapphire 蓝宝石戒指",
    "尺寸 Size 12 号",
    "顺丰 SF Express 包邮",
    "限时 Limited Offer 48h",
]


def _fbm(h: int, w: int, octaves: int, seed: int) -> np.ndarray:
    """多八度值噪声（fBm）。纯 numpy、可复现、不依赖外部图片。"""
    rng = np.random.default_rng(seed)
    acc = np.zeros((h, w), dtype=np.float32)
    amp = 1.0
    total = 0.0
    for octave in range(octaves):
        cells = 2 ** (octave + 2)
        grid = rng.random((cells, cells)).astype(np.float32)
        # 双线性放大到全图
        ys = np.linspace(0, cells - 1, h, dtype=np.float32)
        xs = np.linspace(0, cells - 1, w, dtype=np.float32)
        y0 = np.floor(ys).astype(int)
        x0 = np.floor(xs).astype(int)
        y1 = np.clip(y0 + 1, 0, cells - 1)
        x1 = np.clip(x0 + 1, 0, cells - 1)
        fy = (ys - y0)[:, None]
        fx = (xs - x0)[None, :]
        top = grid[y0][:, x0] * (1 - fx) + grid[y0][:, x1] * fx
        bot = grid[y1][:, x0] * (1 - fx) + grid[y1][:, x1] * fx
        acc += amp * (top * (1 - fy) + bot * fy)
        total += amp
        amp *= 0.55
    return acc / max(total, 1e-6)


def background(
    width: int,
    height: int,
    n_frames: int,
    seed: int,
    low_contrast: bool,
    *,
    mode: str = "flat",
    texture: int = 4,
    highlight: float = 0.5,
    motion: float = 1.0,
) -> np.ndarray:
    """慢速平移背景。

    mode="flat"：平滑渐变（适合测 OCR/抽帧，擦除太容易）
    mode="fbm" ：多八度噪声 + 高斯高光，用来做 M5 的**可控难度** ablative 测试：
                 texture 控制纹理复杂度、highlight 控制高光强度、motion 控制运动幅度。
    """
    rng = np.random.default_rng(seed)
    big_h, big_w = int(height * 2), int(width * 2)
    if mode == "fbm":
        base = np.empty((big_h, big_w, 3), dtype=np.float32)
        for ch in range(3):
            base[..., ch] = _fbm(big_h, big_w, max(1, texture), seed + ch * 17)
        base = base * 210.0 + 20.0
        if highlight > 0:
            yy, xx = np.mgrid[0:big_h, 0:big_w].astype(np.float32)
            blobs = np.zeros_like(xx)
            for _ in range(4):
                cy, cx = rng.uniform(0, big_h), rng.uniform(0, big_w)
                sigma = rng.uniform(30, 90)
                blobs += np.exp(-(((yy - cy) ** 2 + (xx - cx) ** 2) / (2 * sigma**2)))
            base = np.clip(base + blobs[..., None] * 120.0 * highlight, 0, 255)
        # 饱和度变化：往灰度靠一点再拉回来
        gray = base.mean(axis=2, keepdims=True)
        base = np.clip(gray + (base - gray) * (0.6 + 0.8 * highlight), 0, 255)
    else:
        yy, xx = np.mgrid[0:big_h, 0:big_w].astype(np.float32)
        base = np.stack(
            [
                90 + 70 * np.sin(xx / 380.0 + 0.4) * np.cos(yy / 520.0),
                110 + 60 * np.cos(xx / 420.0 - 0.7) * np.sin(yy / 600.0),
                140 + 50 * np.sin((xx + yy) / 700.0),
            ],
            axis=-1,
        )
    if low_contrast:
        base = base * 0.35 + 120.0
    noise = rng.normal(0, 4.5, (big_h, big_w, 3)).astype(np.float32)
    frames = np.empty((n_frames, height, width, 3), dtype=np.uint8)
    for i in range(n_frames):
        ox = int(motion * (40 * np.sin(i / 45.0) + i * 0.25)) % max(1, big_w - width)
        oy = int(motion * (25 * np.cos(i / 60.0))) % max(1, big_h - height)
        canvas = base[oy : oy + height, ox : ox + width] + noise[oy : oy + height, ox : ox + width]
        frames[i] = np.clip(canvas, 0, 255).astype(np.uint8)
    return frames


def add_watermark(frame: np.ndarray, text: str, font_path: Path) -> np.ndarray:
    """右上角常驻水印：用来测试 M2 的假阳性过滤（常驻文本默认应被丢弃）。"""
    style = TextStyle(font_path=font_path, font_size=26, fill=(255, 255, 255), shadow_offset=(0, 1), shadow_blur=2)
    block = render_block(text, style)
    return paste_block(frame, block, top_left=(frame.shape[1] - block.width - 16, 40))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--variant", default="basic",
                    choices=["basic", "low_contrast", "watermark", "fast", "mixed", "photo", "en"])
    ap.add_argument("--background", default=None, choices=["flat", "fbm"], help="默认：photo→fbm，其余→flat")
    ap.add_argument("--texture", type=int, default=4, help="fBm 八度数（越大越复杂）")
    ap.add_argument("--highlight", type=float, default=0.5, help="高斯高光强度 0~1")
    ap.add_argument("--motion", type=float, default=1.0, help="背景运动幅度倍数")
    ap.add_argument("--width", type=int, default=720)
    ap.add_argument("--height", type=int, default=1280)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--font", default=None, help="中文字体路径；默认自动找系统字体")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--crf", type=int, default=18)
    args = ap.parse_args()

    if args.font:
        font_path = Path(args.font)
    elif args.variant == "en":
        latin = Path(r"C:\Windows\Fonts\arial.ttf")
        font_path = latin if latin.exists() else Path(r"C:\Windows\Fonts\times.ttf")
    else:
        font_path = default_cjk_font()
    low = args.variant == "low_contrast"
    if args.variant == "fast":
        lines, per_line = FAST_LINES, 0.40
    elif args.variant == "en":
        lines, per_line = EN_LINES, 2.0
    elif args.variant == "mixed":
        lines, per_line = MIXED_LINES, 2.0
    else:
        lines, per_line = LINES, 2.0
    total_s = max(4.0, len(lines) * per_line)
    n_frames = int(total_s * args.fps)

    print(f"生成 {args.variant}: {args.width}x{args.height} @{args.fps}fps, {total_s:.1f}s, 字体={font_path.name}")
    bg_mode = args.background or ("fbm" if args.variant == "photo" else "flat")
    bg = background(
        args.width, args.height, n_frames, args.seed, low,
        mode=bg_mode, texture=args.texture, highlight=args.highlight, motion=args.motion,
    )
    print(f"  背景: {bg_mode} texture={args.texture} highlight={args.highlight} motion={args.motion}")

    fill = (235, 235, 235) if low else (255, 255, 255)
    style = TextStyle(
        font_path=font_path,
        font_size=int(args.height * 0.0265),  # 720 宽竖屏 ≈ 34px，贴近真实样本
        fill=fill,
        shadow_offset=(0, 3),
        shadow_blur=6.0 if not low else 2.0,
        shadow_alpha=170,
    )
    font = load_font(str(font_path), style.font_size)
    probe = "H" if args.variant == "en" else "国"
    bbox = font.getbbox(probe)
    print(f"  字号 {style.font_size}px（实测字高 {bbox[3] - bbox[1]}px）")

    # 预渲染每条字幕（避免逐帧重绘）
    cache: dict[str, Image.Image] = {}
    for ln in lines:
        cache[ln] = render_block(ln, style)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "tools/bin/ffmpeg/bin/ffmpeg.exe",
        "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{args.width}x{args.height}", "-r", str(args.fps), "-i", "-",
        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-shortest",
        "-c:v", "libx264", "-preset", "medium", "-crf", str(args.crf), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "64k",
        str(out),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    assert proc.stdin is not None

    line_idx = 0
    for i in range(n_frames):
        frame = bg[i]
        t = i / args.fps
        idx = min(len(lines) - 1, int(t / per_line))
        if idx != line_idx:
            line_idx = idx
        block = cache[lines[idx]]
        # 字幕基线放在 76% 高度（贴近两个真实样本的 73%~78%）
        frame = paste_block(frame, block, baseline_y=int(args.height * 0.760))
        if args.variant == "watermark":
            frame = add_watermark(frame, "珠宝小店", font_path)
        proc.stdin.write(frame.tobytes())

    proc.stdin.close()
    err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
    rc = proc.wait()
    if rc != 0:
        print(f"编码失败 rc={rc}\n{err[:800]}")
        raise SystemExit(1)
    print(f"完成: {out} ({out.stat().st_size / 1e6:.2f} MB)")

    # 同时产出"标准答案"：合成样本的最大价值就是 GT 已知，标定不用靠启发式分割
    gt = {
        "video": str(out.resolve()),
        "variant": args.variant,
        "fps": args.fps,
        "line_duration": per_line,
        "lines": lines,
        "segments": [
            [round(i * per_line, 3), round(min((i + 1) * per_line, total_s), 3)]
            for i in range(len(lines))
        ],
        "subtitle_baseline_ratio": 0.760,
        "watermark": args.variant == "watermark",
    }
    gt_path = out.with_suffix(out.suffix + ".gt.json")
    gt_path.write_text(json.dumps(gt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"GT: {gt_path}（{len(gt['segments'])} 段，每段 {per_line}s）")


if __name__ == "__main__":
    main()
