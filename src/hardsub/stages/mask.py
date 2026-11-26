"""S80 mask：由字幕片段生成擦除掩膜（纯 CPU）。

**M5 定版策略（第 5 轮排查后）：矩形硬覆盖，不做笔画细化。**

历史教训：早期用 `text_mask`（亮+强梯度）取笔画再膨胀，但白色笔画的柔化投影
是"暗+弱梯度"，永远抓不到，导致下缘漏擦 20px；而漏字是不可接受的红线。
既然 LaMa 的 GPU 推理固定吃 512×512、与掩膜面积无关，那就用矩形把风险焊死：
`pad = 0.5 × glyph_h`，四边各扩，`h = bbox.h + 2*pad`。

产物：`masks/index.json` + `masks/<segment_id>.npz`（mask/feather/bbox）。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from ..config import AppConfig
from ..contracts.subtitles import BBox, Subtitles
from ..errors import StageError
from ..media.reader import sample_frames
from ..orchestrator.stage import Stage, StageContext, StageSpec

PAD_RATIO = 0.5  # 四边各扩 0.5 × 字高


class MaskStage(Stage):
    spec = StageSpec(
        id="s80_mask",
        title="生成擦除掩膜（矩形硬覆盖）",
        deps=("s60_align",),
        version="6",
        produces=("masks", "index"),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {"mask": cfg.mask.model_dump(mode="json")}

    def run(self, ctx: StageContext) -> dict[str, Path]:
        meta = ctx.video_meta()
        if meta is None:
            raise StageError("缺少 probe 产物")
        subs = Subtitles.model_validate_json(
            Path(ctx.upstream["s60_align"]["segments_final"]).read_text(encoding="utf-8")
        )
        video = Path(ctx.manifest.input_path)
        mcfg = ctx.cfg.mask

        out_dir = ctx.path("masks/dummy").parent
        entries: list[dict] = []
        t0 = time.perf_counter()

        for seg in subs.segments:
            if seg.region_type != "subtitle":
                continue
            mid = (seg.start + seg.end) / 2
            frame = next(iter(sample_frames(str(video), [mid])), None)
            if frame is None:
                continue
            h_img, w_img = frame.rgb.shape[:2]

            glyph_h = float(seg.style.glyph_height_px) if (seg.style and seg.style.glyph_height_px) else float(seg.bbox.h)
            # 方案 E：绝对像素覆盖。OCR 框只有真实高度的 48%，
            # 上下各强行扩 1.2×字高、左右 0.6×字高；LaMa 不怕多擦，只怕少擦。
            pad_v = int(round(1.2 * glyph_h))
            pad_h = int(round(0.6 * glyph_h))
            x0 = max(0, seg.bbox.x - pad_h); x1 = min(w_img, seg.bbox.x2 + pad_h)
            y0 = max(0, seg.bbox.y - pad_v); y1 = min(h_img, seg.bbox.y2 + pad_v)
            box = BBox(x=x0, y=y0, w=max(1, x1 - x0), h=max(1, y1 - y0))
            pad = pad_v

            # 唯一路径：整块矩形覆盖
            mask = np.ones((box.h, box.w), dtype=bool)
            if mcfg.feather_px > 0:
                feather = np.asarray(
                    Image.fromarray((mask * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(mcfg.feather_px))
                )
            else:
                feather = (mask * 255).astype(np.uint8)

            npz = out_dir / f"{seg.segment_id}.npz"
            np.savez_compressed(
                npz,
                mask=mask.astype(np.uint8),
                feather=feather,
                bbox=np.array([box.x, box.y, box.w, box.h], dtype=np.int32),
            )
            entries.append(
                {
                    "segment_id": seg.segment_id,
                    "file": npz.name,
                    "bbox": [box.x, box.y, box.w, box.h],
                    "start": seg.start,
                    "end": seg.end,
                    "dilation_px": pad,
                    "mask_px": int(mask.sum()),
                    "file_bytes": npz.stat().st_size,
                }
            )

        elapsed = time.perf_counter() - t0
        index = {
            "video": str(video),
            "width": meta.display_width,
            "height": meta.display_height,
            "n_segments": len(entries),
            "elapsed_s": round(elapsed, 2),
            "total_mask_px": sum(e["mask_px"] for e in entries),
            "pad_ratio": PAD_RATIO,
            "feather_px": mcfg.feather_px,
            "segments": entries,
        }
        ip = ctx.write_json("masks/index.json", index)
        ctx.log(
            f"掩膜 {len(entries)} 张（矩形 {PAD_RATIO}×字高），耗时 {elapsed:.2f}s，"
            f"总覆盖 {index['total_mask_px'] / 1e3:.0f}k px"
        )
        return {"masks": out_dir / entries[0]["file"] if entries else ip, "index": ip}


def _clamp(b: BBox, w: int, h: int) -> BBox:
    x = max(0, min(b.x, w - 1))
    y = max(0, min(b.y, h - 1))
    return BBox(x=x, y=y, w=max(1, min(b.w, w - x)), h=max(1, min(b.h, h - y)))
