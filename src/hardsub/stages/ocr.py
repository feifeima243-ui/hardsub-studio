"""S30 ocr：**变更驱动**识别。

为什么不是"每个采样帧都 OCR"：
- M2 实测单帧 OCR ≈ 150~200ms（det 就占 130~165ms，且与输入尺寸无关）；
- 12fps 下 32 秒视频有 384 帧 → 若全跑约 70 秒，不可接受。

做法：在候选时间窗内按 fine_fps 解码（解码+掩膜 ≈ 5ms/帧），
但只在「该区域文字签名变了 / 首次 / 距上次超过 max_gap」时才调 OCR。
字幕是静态的，一行持续 1~3 秒，实际 OCR 次数通常降到 1/5 ~ 1/10。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np

from ..backends.ocr import build_ocr
from ..config import AppConfig
from ..contracts.regions import RegionIndex
from ..contracts.subtitles import BBox
from ..errors import StageError
from ..media.reader import sample_frames
from ..media.sampler import dense_windows
from ..orchestrator.stage import Stage, StageContext, StageSpec
from ..runtime.progress_hook import ProgressReporter
from ..vision.textmask import mask_signature, signature_change, text_mask


class OcrStage(Stage):
    spec = StageSpec(
        id="s30_ocr",
        title="变更驱动 OCR（候选窗内加密）",
        deps=("s20_detect",),
        version="2",
        heavy=True,
        produces=("lines", "summary"),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {
            "ocr": [
                cfg.ocr.backend,
                cfg.ocr.sample_fps_fine,
                cfg.ocr.change_threshold,
                cfg.ocr.max_gap_s,
                cfg.ocr.min_conf,
            ]
        }

    def run(self, ctx: StageContext) -> dict[str, Path]:
        meta = ctx.video_meta()
        if meta is None:
            raise StageError("缺少 probe 产物")
        video = Path(ctx.manifest.input_path)

        regions = RegionIndex.model_validate_json(
            Path(ctx.upstream["s20_detect"]["regions"]).read_text(encoding="utf-8")
        )
        windows = [
            (float(s), float(e))
            for s, e in json.loads(Path(ctx.upstream["s20_detect"]["windows"]).read_text(encoding="utf-8"))["windows"]
        ]
        subs = [t for t in regions.tracks if t.region_type == "subtitle"]
        titles = [t for t in regions.tracks if t.region_type == "title"]
        if not subs and not titles:
            ctx.log("没有候选区域，输出空结果")
            return self._write_empty(ctx, meta)

        # title 窗口也要采：**不是为了翻译**，而是为了把标题文本记录下来（M6 决策时要看）
        title_windows = [(max(0.0, t.t_start - 0.2), min(meta.duration_s, t.t_end + 0.2)) for t in titles]
        windows = _merge_windows(windows + title_windows)
        active = subs + titles
        times = dense_windows(windows, meta.duration_s, ctx.cfg.ocr.sample_fps_fine, pad_s=0.3)
        ctx.log(
            f"候选窗 {len(windows)} 段（字幕 {len(subs)} / 标题 {len(titles)}）"
            f" → 采样 {len(times)} 帧 @{ctx.cfg.ocr.sample_fps_fine:g}fps"
        )

        backend = build_ocr(ctx.cfg.ocr)
        lines: list[dict] = []
        last_sig: dict[str, np.ndarray] = {}
        last_t: dict[str, float] = {}
        title_ocr_count: dict[str, int] = {}
        n_calls = 0
        ocr_ms: list[float] = []
        t_start = time.perf_counter()
        try:
            reporter = ProgressReporter(ctx.log, len(times))
            for _fi, fr in enumerate(sample_frames(str(video), times)):
                reporter.update(_fi)
                need_tracks: list[str] = []
                for tr in active:
                    if not (tr.t_start - 0.5 <= fr.t <= tr.t_end + 0.5):
                        continue
                    # title 只记录文本，不参与逐字校对：整段最多识别 1 次，省时间
                    if tr.region_type == "title" and title_ocr_count.get(tr.region_id, 0) >= 1:
                        continue
                    crop = _crop(fr.rgb, tr.bbox)
                    if crop is None:
                        continue
                    sig = mask_signature(text_mask(crop))
                    prev = last_sig.get(tr.region_id)
                    changed = prev is None or signature_change(prev, sig) >= ctx.cfg.ocr.change_threshold
                    stale = (fr.t - last_t.get(tr.region_id, -1e9)) >= ctx.cfg.ocr.max_gap_s
                    if changed or stale:
                        last_sig[tr.region_id] = sig
                        last_t[tr.region_id] = fr.t
                        need_tracks.append(tr.region_id)

                if not need_tracks:
                    continue

                t0 = time.perf_counter()
                found = backend.run(fr.rgb)
                ocr_ms.append((time.perf_counter() - t0) * 1000)
                n_calls += 1
                for rid in need_tracks:
                    tr_hit = next((t for t in active if t.region_id == rid), None)
                    if tr_hit is not None and tr_hit.region_type == "title":
                        title_ocr_count[rid] = title_ocr_count.get(rid, 0) + 1
                for ln in found:
                    rid = self._assign(ln.bbox, active)
                    lines.append(
                        {
                            "t": round(fr.t, 4),
                            "frame": fr.index,
                            "region_id": rid or "",
                            "bbox": [ln.bbox.x, ln.bbox.y, ln.bbox.w, ln.bbox.h],
                            "text": ln.text,
                            "conf": round(ln.conf, 4),
                        }
                    )
        finally:
            backend.close()

        elapsed = time.perf_counter() - t_start
        out = ctx.path("ocr/lines.jsonl")
        with out.open("w", encoding="utf-8") as fh:
            for rec in lines:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

        summary = {
            "scanned_frames": len(times),
            "ocr_calls": n_calls,
            "ocr_ratio": round(n_calls / max(1, len(times)), 3),
            "lines": len(lines),
            "elapsed_s": round(elapsed, 2),
            "ocr_ms_median": round(float(np.median(ocr_ms)), 1) if ocr_ms else None,
            "ocr_ms_p90": round(float(np.percentile(ocr_ms, 90)), 1) if ocr_ms else None,
            "engine": backend.versions,
            "sample_fps_fine": ctx.cfg.ocr.sample_fps_fine,
            "change_threshold": ctx.cfg.ocr.change_threshold,
        }
        sp = ctx.write_json("ocr/summary.json", summary)
        ctx.log(
            f"OCR 调用 {n_calls}/{len(times)} 帧（{summary['ocr_ratio']:.0%}），"
            f"单帧中位 {summary['ocr_ms_median']}ms，总耗时 {elapsed:.1f}s，得到 {len(lines)} 行"
        )
        ctx.log(f"引擎: {backend.versions}")
        return {"lines": out, "summary": sp}

    # ------------------------------------------------------------------

    def _write_empty(self, ctx: StageContext, meta) -> dict[str, Path]:
        out = ctx.path("ocr/lines.jsonl")
        out.write_text("", encoding="utf-8")
        sp = ctx.write_json("ocr/summary.json", {"scanned_frames": 0, "ocr_calls": 0, "lines": 0})
        return {"lines": out, "summary": sp}

    def _assign(self, box: BBox, tracks) -> str | None:
        best, best_dy = None, 1e9
        for tr in tracks:
            tb = tr.bbox
            dy = abs(box.cy - tb.cy)
            if dy < best_dy and dy <= max(1.0, 0.8 * max(box.h, tb.h)):
                best, best_dy = tr.region_id, dy
        return best


def _crop(rgb: np.ndarray, bbox: BBox) -> np.ndarray | None:
    h, w = rgb.shape[:2]
    pad = 6
    x0, y0 = max(0, bbox.x - pad), max(0, bbox.y - pad)
    x1, y1 = min(w, bbox.x2 + pad), min(h, bbox.y2 + pad)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None
    return rgb[y0:y1, x0:x1]


def _merge_windows(windows: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for s, e in sorted(windows):
        if out and s <= out[-1][1] + 0.05:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(round(s, 3), round(e, 3)) for s, e in out]
