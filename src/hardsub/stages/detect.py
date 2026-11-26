"""S20 detect：3fps 粗扫 → 文本候选框 → 区域轨迹。

只跑 **det**，不做识别（识别贵，单帧约 150~200ms，见 backends/ocr/rapidocr.py 注释）。
产物：
- ``regions.json``   区域轨迹（区分 subtitle / title）
- ``windows.json``   供 S30 加密采样的时间窗
- ``det/frame_XXXX.json``  逐帧原始框（可视化和调参用）
- ``overlay/frame_XXXX.png`` 框画到帧上（调参时"看得到"比"看数字"快一个数量级）
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from ..backends.ocr import build_ocr
from ..config import AppConfig
from ..contracts.media import Shot
from ..contracts.regions import RegionIndex, RegionTrack
from ..contracts.subtitles import BBox
from ..errors import StageError
from ..media.reader import Frame, sample_frames
from ..orchestrator.stage import Stage, StageContext, StageSpec


@dataclass
class _Track:
    boxes: list[tuple[float, BBox]] = field(default_factory=list)

    @property
    def last(self) -> BBox:
        return self.boxes[-1][1]

    def max_run(self, step_s: float) -> int:
        """最长连续出现段。真实文字会连续多帧出现；反光/首饰高光通常是孤立的一两帧。"""
        if not self.boxes:
            return 0
        best = cur = 1
        for (_t0, _b0), (t1, _b1) in zip(self.boxes, self.boxes[1:]):
            if t1 - _t0 <= step_s * 1.8:
                cur += 1
                best = max(best, cur)
            else:
                cur = 1
        return best


def _match_score(box: BBox, prev: BBox, cfg) -> float:
    """字幕带内匹配：允许宽度变化（换行后字数不同），但垂直位置和字高必须接近。"""
    max_h = max(box.h, prev.h)
    dy = abs(box.cy - prev.cy)
    if dy > cfg.center_dy_ratio * max_h:
        return -1.0
    dh = abs(box.h - prev.h) / max_h
    if dh > cfg.height_ratio_tol:
        return -1.0
    dx = abs(box.cx - prev.cx) / max(1, max(box.w, prev.w))
    return 1.0 - 0.45 * dh - 0.35 * min(1.0, dx) - 0.20 * (dy / max(1.0, max_h))


def _build_tracks(samples: list[tuple[float, list[BBox]]], cfg) -> list[_Track]:
    tracks: list[_Track] = []
    for t, boxes in samples:
        used: set[int] = set()
        for box in sorted(boxes, key=lambda b: b.y):
            best, best_score = None, cfg.iou_match
            for i, tr in enumerate(tracks):
                if i in used or not tr.boxes:
                    continue
                sc = _match_score(box, tr.last, cfg)
                if sc > best_score:
                    best, best_score = i, sc
            if best is None:
                tracks.append(_Track([(t, box)]))
                used.add(len(tracks) - 1)
            else:
                tracks[best].boxes.append((t, box))
                used.add(best)
    return tracks


class DetectStage(Stage):
    spec = StageSpec(
        id="s20_detect",
        title="候选区域检测（3fps 粗扫）",
        deps=("s10_extract",),
        version="1",
        heavy=True,
        produces=("regions", "windows", "det_raw", "overlay"),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {
            "ocr": [cfg.ocr.backend, cfg.ocr.sample_fps_coarse, cfg.ocr.det_limit_side_len,
                    cfg.ocr.det_limit_type, cfg.ocr.min_box_height_px, cfg.ocr.escalate_fps],
            "regions": cfg.regions.model_dump(mode="json"),
        }

    def run(self, ctx: StageContext) -> dict[str, Path]:
        meta = ctx.video_meta()
        if meta is None:
            raise StageError("缺少 probe 产物")
        video = Path(ctx.manifest.input_path)
        plan = json.loads(Path(ctx.upstream["s10_extract"]["plan"]).read_text(encoding="utf-8"))
        coarse_times = [p["t"] for p in plan["coarse"]]

        backend = build_ocr(ctx.cfg.ocr)
        shots = json.loads(Path(ctx.upstream["s10_extract"]["shots"]).read_text(encoding="utf-8"))["shots"]
        cuts = [float(s["start_s"]) for s in shots[1:]]
        try:
            samples, overlays = self._scan(ctx, backend, video, coarse_times, 0, cuts=cuts)
            tracks = _build_tracks(samples, ctx.cfg.regions)
            region_tracks = self._classify(
                tracks, samples, meta.duration_s, ctx.cfg.regions, ctx.cfg.ocr.sample_fps_coarse
            )

            # 空档补扫：候选区之外用 escalate_fps 再看一遍，捞"一闪而过"的短句
            gaps = self._gaps(region_tracks, meta.duration_s, ctx.cfg.regions.gap_scan_min_s)
            if gaps and ctx.cfg.ocr.escalate_max_frames > 0:
                extra_times = self._gap_times(gaps, ctx.cfg.ocr.escalate_fps, ctx.cfg.ocr.escalate_max_frames)
                if extra_times:
                    ctx.log(f"空档补扫: {len(gaps)} 段, {len(extra_times)} 帧 @{ctx.cfg.ocr.escalate_fps:g}fps")
                    samples2, overlays2 = self._scan(ctx, backend, video, extra_times, 1000, keep_overlay=False)
                    merged = samples + samples2
                    tracks2 = _build_tracks(merged, ctx.cfg.regions)
                    region_tracks = self._classify(
                        tracks2, merged, meta.duration_s, ctx.cfg.regions, ctx.cfg.ocr.sample_fps_coarse
                    )
                    overlays.update(overlays2)
        finally:
            backend.close()

        windows = self._windows(region_tracks, meta.duration_s, ctx.cfg.regions.merge_gap_s)

        index = RegionIndex(
            video_width=meta.display_width,
            video_height=meta.display_height,
            sample_fps=ctx.cfg.ocr.sample_fps_coarse,
            n_samples=len(samples),
            tracks=region_tracks,
        )
        regions_path = ctx.path("regions.json")
        regions_path.write_text(index.model_dump_json(indent=2), encoding="utf-8")
        windows_path = ctx.write_json("windows.json", {"windows": [list(w) for w in windows]})

        det_index = ctx.write_json(
            "det_index.json", {"frames": {k: str(v.relative_to(ctx.run_dir)) for k, v in overlays.items()}}
        )
        det_files = sorted(p.name for p in (ctx.dir / "det").glob("*.json"))
        det_list = ctx.write_json("det_frames.json", {"count": len(det_files), "frames": det_files})

        n_sub = len(index.subtitles())
        n_title = len(index.titles())
        stats = getattr(self, "_last_det_stats", {})
        if stats:
            ctx.log(f"det 调用 {stats['det_calls']}/{stats['samples']} 帧（复用其余帧）")
        ctx.log(f"轨迹: {len(region_tracks)} 条（字幕 {n_sub} / 标题 {n_title}）；时间窗 {len(windows)} 段")
        if n_title:
            ctx.log(f"[告警] 检测到 {n_title} 条大字标题轨迹（标题不翻译、不烧录，M6 再决策）")

        return {
            "regions": regions_path,
            "windows": windows_path,
            "overlay_index": det_index,
            "det_index": det_list,
        }

    # ------------------------------------------------------------------

    def _scan(self, ctx: StageContext, backend, video: Path, times: list[float], id_offset: int,
              *, keep_overlay: bool = True, cuts: list[float] | None = None
              ) -> tuple[list[tuple[float, list[BBox]]], dict[str, Path]]:
        samples: list[tuple[float, list[BBox]]] = []
        overlays: dict[str, Path] = {}
        det_dir = ctx.path("det/dummy")
        det_dir = det_dir.parent
        ov_dir = ctx.path("overlay/dummy").parent
        cuts = sorted(cuts or [])
        reuse_n = max(1, ctx.cfg.ocr.det_reuse_frames)
        last_boxes: list[BBox] = []
        last_t = -1e9
        last_luma: float | None = None
        cnt = 0
        n_det = 0
        for fr in sample_frames(str(video), times):
            luma = float(fr.rgb.mean())
            cut_hit = any(last_t < c <= fr.t for c in cuts)
            luma_jump = last_luma is not None and abs(luma - last_luma) > ctx.cfg.ocr.det_luma_jump
            if not last_boxes or cnt >= reuse_n or cut_hit or luma_jump:
                boxes = backend.detect(fr.rgb)
                last_boxes = boxes
                n_det += 1
                cnt = 0
            else:
                boxes = last_boxes
            cnt += 1
            last_luma = luma
            last_t = fr.t
            samples.append((fr.t, boxes))
            fid = f"f{id_offset + fr.index:06d}"
            payload = {
                "t": round(fr.t, 4),
                "frame": fr.index,
                "boxes": [[b.x, b.y, b.w, b.h] for b in boxes],
                "reused": boxes is last_boxes and n_det > 0 and cnt > 1,
            }
            (det_dir / f"{fid}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            if keep_overlay:
                p = ov_dir / f"{fid}.png"
                _draw_overlay(fr, boxes).save(p)
                overlays[fid] = p
        self._last_det_stats = {"det_calls": n_det, "samples": len(times)}
        return samples, overlays

    def _classify(
        self, tracks: list[_Track], samples, duration: float, cfg, sample_fps: float
    ) -> list[RegionTrack]:
        if not tracks:
            return []
        all_heights = [b.h for _, boxes in samples for b in boxes]
        global_med = float(np.median(all_heights)) if all_heights else 1.0

        out: list[RegionTrack] = []
        dropped = 0
        step = 1.0 / max(sample_fps, 0.1)
        for i, tr in enumerate(tracks):
            if not tr.boxes:
                continue
            # 孤立检测（只出现 1~2 帧且不连续）当噪声丢掉：首饰反光/高光常被 det 误报成文字
            if tr.max_run(step) < 2 and len(tr.boxes) < 3:
                dropped += 1
                continue
            ts = np.array([t for t, _ in tr.boxes])
            bboxes = [b for _, b in tr.boxes]
            mx = np.median([b.x for b in bboxes])
            my = np.median([b.y for b in bboxes])
            mw = np.median([b.w for b in bboxes])
            mh = float(np.median([b.h for b in bboxes]))
            t0, t1 = float(ts.min()), float(ts.max())
            expected = max(1.0, (t1 - t0) * max(sample_fps, 0.1) + 1.0)
            coverage = min(1.0, len(tr.boxes) / expected)

            is_title = mh >= max(cfg.title_height_ratio * global_med, cfg.title_min_height_px)
            out.append(
                RegionTrack(
                    region_id=f"r{i:02d}",
                    region_type="title" if is_title else "subtitle",
                    bbox=BBox(x=int(mx), y=int(my), w=int(mw), h=int(mh)),
                    median_height=mh,
                    t_start=t0,
                    t_end=t1,
                    n_frames=len(tr.boxes),
                    coverage=coverage,
                    note=f"global_med_h={global_med:.1f}",
                )
            )
        out.sort(key=lambda r: (r.bbox.y, r.t_start))
        for i, r in enumerate(out):
            r.region_id = f"r{i:02d}"
        if dropped:
            for r in out:
                if r.note:
                    r.note = f"{r.note}; dropped_noise={dropped}"
                else:
                    r.note = f"dropped_noise={dropped}"
        return out

    def _gaps(self, tracks: list[RegionTrack], duration: float, min_gap: float) -> list[tuple[float, float]]:
        spans = sorted((t.t_start, t.t_end) for t in tracks if t.n_frames > 0)
        gaps: list[tuple[float, float]] = []
        cursor = 0.0
        for s, e in spans:
            if s - cursor >= min_gap:
                gaps.append((cursor, s))
            cursor = max(cursor, e)
        if duration - cursor >= min_gap:
            gaps.append((cursor, duration))
        return gaps

    def _gap_times(self, gaps, fps: float, budget: int) -> list[float]:
        out: list[float] = []
        for s, e in gaps:
            n = max(1, int((e - s) * fps))
            for i in range(n):
                out.append(round(s + (i + 0.5) / fps, 4))
                if len(out) >= budget:
                    return sorted(set(out))
        return sorted(set(out))

    def _windows(self, tracks: list[RegionTrack], duration: float, gap: float) -> list[tuple[float, float]]:
        spans = sorted((max(0.0, t.t_start - 0.2), min(duration, t.t_end + 0.2))
                       for t in tracks if t.region_type == "subtitle" and t.n_frames > 0)
        merged: list[list[float]] = []
        for s, e in spans:
            if merged and s - merged[-1][1] <= gap:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        return [(round(s, 3), round(e, 3)) for s, e in merged]


def _draw_overlay(fr: Frame, boxes: list[BBox], *, color=(0, 255, 0)) -> Image.Image:
    img = Image.fromarray(fr.rgb)
    draw = ImageDraw.Draw(img)
    for i, b in enumerate(boxes):
        draw.rectangle([b.x, b.y, b.x2 - 1, b.y2 - 1], outline=color, width=2)
        draw.text((b.x + 2, max(0, b.y - 12)), f"{i}:{b.h}px", fill=color)
    draw.text((6, 6), f"t={fr.t:.2f}s  boxes={len(boxes)}", fill=(255, 80, 80))
    return img
