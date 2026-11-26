"""导出 title 区域样例图：让人眼确认"中部大字标题"没有被误收进 subtitle。

为什么需要：title 是 M2 的 `region_type` 分流结果，靠"字高 > 全局中位数 × 1.8"判定。
这个阈值只能用眼睛验收——数字看不出来它到底框住了什么。

用法：
    python tools/export_title_samples.py --run-dir runs/m3_b --out docs/assets/m3_titles.png
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hardsub.media.reader import sample_frames  # noqa: E402
from hardsub.subs.raster import default_cjk_font, load_font  # noqa: E402


def _crop(rgb: np.ndarray, box: list[int], pad: int = 10) -> np.ndarray:
    x, y, w, h = box
    h0, w0 = rgb.shape[:2]
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(w0, x + w + pad), min(h0, y + h + pad)
    return rgb[y0:y1, x0:x1]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--out", default="docs/assets/m3_titles.png")
    ap.add_argument("--max-items", type=int, default=5)
    args = ap.parse_args()

    run = Path(args.run_dir)
    tp = run / "stages" / "s40_segment" / "segments" / "segments_title.json"
    if not tp.exists():
        raise SystemExit(f"没有 title 片段: {tp}")
    titles = json.loads(tp.read_text(encoding="utf-8"))[: args.max_items]
    if not titles:
        raise SystemExit("title 片段为空")

    man = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    video = man["input_path"]

    tiles: list[tuple[str, Image.Image]] = []
    for t in titles:
        mid = (t["start"] + t["end"]) / 2
        frame = next(iter(sample_frames(video, [mid])), None)
        if frame is None:
            continue
        crop = _crop(frame.rgb, t["bbox"] if isinstance(t["bbox"], list) else [t["bbox"]["x"], t["bbox"]["y"], t["bbox"]["w"], t["bbox"]["h"]])
        img = Image.fromarray(crop)
        if img.width < 420:  # 小图放大，方便看清
            scale = 420 / img.width
            img = img.resize((420, max(1, int(img.height * scale))), Image.LANCZOS)
        label = f'{t["segment_id"]}  {t["start"]:.2f}-{t["end"]:.2f}s  {t["source_text"]!r}'
        tiles.append((label, img))

    font = load_font(str(default_cjk_font()), 18)
    width = max(img.width for _, img in tiles) + 24
    label_h = 28
    height = sum(img.height + label_h + 12 for _, img in tiles) + 40
    canvas = Image.new("RGB", (width, height), (24, 24, 28))
    draw = ImageDraw.Draw(canvas)
    draw.text((12, 10), f"{run.name} · title 区域样例（{len(tiles)} 条，不翻译/不烧录）", font=font, fill=(240, 240, 240))
    y = 40
    for label, img in tiles:
        draw.text((12, y), label, font=font, fill=(120, 220, 160))
        y += label_h
        canvas.paste(img, (12, y))
        y += img.height + 12

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out)
    print(f"已导出 {len(tiles)} 条 -> {out} ({out.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
