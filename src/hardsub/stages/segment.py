"""S40 segment：跨帧去重 → 字幕片段 → 假阳性过滤。

三条 M2 决策（来自评审）：
1. ``region_type=title`` 的轨迹**永不判为假阳性**（它是真实文字，不是背景），
   只记录到 ``segments_title.json``，不进入翻译/烧录；
2. 常驻水印（覆盖率 > watermark_coverage 且几乎无变化）判为 ``fp_suspect``，
   移到 ``rejected.json`` 而不是静默删除；
3. 时间轴只是**初值**：M2 用采样时刻外推，M3 会用视觉事件边界 + ASR 重算。
"""

from __future__ import annotations

import json
import re
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

from ..config import AppConfig
from ..contracts.media import VideoMeta
from ..contracts.subtitles import Subtitles
from ..contracts.regions import RegionIndex, RegionTrack
from ..contracts.subtitles import BBox, Segment, Subtitles
from ..errors import StageError
from ..orchestrator.stage import Stage, StageContext, StageSpec

_PUNCT = re.compile(r"[\s，。！？、；：""''（）《》…—,.!?;:\"'()\[\]%-]+")


def _norm(text: str) -> str:
    return _PUNCT.sub("", text)


def _similar(a: str, b: str) -> float:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    # 包含关系：同一行被重复检测（"X\nX" vs "X"）或台词在逐字出现
    if na in nb or nb in na:
        return 0.9
    return SequenceMatcher(None, na, nb).ratio()


class SegmentStage(Stage):
    spec = StageSpec(
        id="s40_segment",
        title="跨帧去重与片段合并",
        deps=("s20_detect", "s30_ocr"),
        version="2",
        # v2: bbox 改为"每条自己的识别框中位数"（M3 边界精修需要），不再复用整条轨迹的中位框
        produces=("segments", "titles", "rejected"),
        validators=(("segments", Subtitles),),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {"regions": cfg.regions.model_dump(mode="json"), "ocr_min_conf": cfg.ocr.min_conf}

    def run(self, ctx: StageContext) -> dict[str, Path]:
        meta = ctx.video_meta()
        if meta is None:
            raise StageError("缺少 probe 产物")
        regions = RegionIndex.model_validate_json(
            Path(ctx.upstream["s20_detect"]["regions"]).read_text(encoding="utf-8")
        )
        lines = [
            json.loads(ln)
            for ln in Path(ctx.upstream["s30_ocr"]["lines"]).read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]

        by_region: dict[str, list[dict]] = {}
        for rec in lines:
            rid = rec.get("region_id") or ""
            by_region.setdefault(rid, []).append(rec)

        segs: list[Segment] = []
        titles: list[Segment] = []
        rejected: list[dict] = []
        sid = 0

        for tr in regions.tracks:
            recs = sorted(by_region.get(tr.region_id, []), key=lambda r: r["t"])
            if not recs:
                continue
            # 同一时刻的多行（双行/双语）合并成一条
            grouped = _group_by_time(recs)
            runs = _merge_runs(grouped, threshold=0.75)

            is_watermark = (
                tr.region_type != "title"
                and tr.coverage >= ctx.cfg.regions.watermark_coverage
                and (tr.t_end - tr.t_start) >= 0.85 * meta.duration_s
                and len(runs) <= 2
            )

            for run in runs:
                sid += 1
                seg = _to_segment(sid, tr, run, meta.duration_s)
                if tr.region_type == "title":
                    # 首饰高光/反光常被 det 误判成大号"文字"，识别结果通常是 1~2 个乱码字符
                    if len(_norm(seg.source_text)) < 3:
                        rejected.append(
                            {
                                "reason": "title_noise",
                                "region_id": tr.region_id,
                                "start": seg.start,
                                "end": seg.end,
                                "text": seg.source_text,
                                "coverage": tr.coverage,
                            }
                        )
                        continue
                    seg.region_type = "title"
                    seg.flags = sorted(set(seg.flags + ["title"]))
                    titles.append(seg)
                elif is_watermark:
                    rejected.append(
                        {
                            "reason": "watermark",
                            "region_id": tr.region_id,
                            "start": seg.start,
                            "end": seg.end,
                            "text": seg.source_text,
                            "coverage": tr.coverage,
                        }
                    )
                else:
                    segs.append(seg)

        segs.sort(key=lambda s: (s.start, s.end))
        titles.sort(key=lambda s: (s.start, s.end))
        segs = _dedupe_segments(segs)
        titles = _dedupe_segments(titles)
        segs = _resolve_overlaps(segs)
        titles = _resolve_overlaps(titles)
        for i, s in enumerate(segs, 1):
            s.segment_id = f"s{i:04d}"
        for i, s in enumerate(titles, 1):
            s.segment_id = f"t{i:04d}"

        out = Subtitles.model_validate({"video": meta.model_dump(mode="json"), "segments": [s.model_dump(mode="json") for s in segs]})
        sp = ctx.path("segments/segments_src.json")
        sp.write_text(out.model_dump_json(indent=2), encoding="utf-8")

        tp = ctx.path("segments/segments_title.json")
        tp.write_text(
            json.dumps([s.model_dump(mode="json") for s in titles], ensure_ascii=False, indent=2), encoding="utf-8"
        )

        rp = ctx.write_json("segments/rejected.json", {"rejected": rejected})

        issues = out.timeline_issues()
        ctx.log(f"字幕片段 {len(segs)} 条；标题片段 {len(titles)} 条；丢弃候选 {len(rejected)} 条")
        if issues:
            ctx.log(f"[QC] 时间轴问题 {len(issues)} 处：{issues[:3]}")
        if titles:
            ctx.log(f"[告警] {len(titles)} 条 title 片段已单独记录，不进入翻译/烧录")
        return {"segments": sp, "titles": tp, "rejected": rp}


def _group_by_time(recs: list[dict]) -> list[tuple[float, list[str], list[float], list[list[int]]]]:
    """同一采样时刻的多行合成一条（按 y 排序），并去掉重复识别。

    同时带回每行的 bbox：M3 的边界精修要用**该条目自己的框**，
    用整条轨迹的中位框会把相邻字幕一起圈进来（M3 首次验收失败的根因之一）。
    """
    buckets: dict[float, list[dict]] = {}
    for r in recs:
        key = round(r["t"] * 10) / 10  # 0.1s 容差
        buckets.setdefault(key, []).append(r)
    out: list[tuple[float, list[str], list[float], list[list[int]]]] = []
    for t in sorted(buckets):
        items = sorted(buckets[t], key=lambda r: r["bbox"][1])
        seen: set[str] = set()
        texts: list[str] = []
        confs: list[float] = []
        boxes: list[list[int]] = []
        for i in items:
            txt = (i.get("text") or "").strip()
            if not txt:
                continue
            n = _norm(txt)
            if n in seen:  # 同一行被重复检测
                continue
            seen.add(n)
            texts.append(txt)
            confs.append(float(i["conf"]))
            boxes.append(list(i["bbox"]))
        if texts:
            out.append((float(np.mean([i["t"] for i in items])), texts, confs, boxes))
    return out


def _merge_runs(grouped, *, threshold: float) -> list[dict]:
    runs: list[dict] = []
    for t, texts, confs, boxes in grouped:
        key = "\n".join(texts)
        # 回看最近 2 个 run：中间夹杂一个过渡帧时，不该把同一行拆成两条
        hit = None
        for cand in runs[-2:]:
            if _similar(key, cand["key"]) >= threshold:
                hit = cand
        if hit is not None:
            hit["end"] = t
            hit["votes"].append(key)
            hit["confs"].extend(confs)
            hit["boxes"].extend(boxes)
            hit["n"] += 1
        else:
            runs.append(
                {
                    "start": t,
                    "end": t,
                    "key": key,
                    "votes": [key],
                    "confs": list(confs),
                    "boxes": list(boxes),
                    "n": 1,
                }
            )
    return runs


def _bbox_from_boxes(boxes: list[list[int]], fallback: BBox) -> BBox:
    """取该条目所有识别行的中位框（并集下界，避免抖动）。"""
    if not boxes:
        return fallback
    arr = np.array(boxes, dtype=np.float64)
    x, y, w, h = (float(v) for v in np.median(arr, axis=0))
    if w <= 1 or h <= 1:
        return fallback
    return BBox(x=int(x), y=int(y), w=int(w), h=int(h))


def _dedupe_segments(segs: list[Segment]) -> list[Segment]:
    """合并时间重叠且文本相同的相邻片段（M2 用采样外推时间，容易产生重叠）。"""
    out: list[Segment] = []
    for s in sorted(segs, key=lambda x: (x.start, x.end)):
        if out and _similar(out[-1].source_text, s.source_text) >= 0.9 and s.start <= out[-1].end + 0.15:
            out[-1].end = max(out[-1].end, s.end)
            out[-1].source_text_votes.extend(s.source_text_votes)
            out[-1].confidence = max(out[-1].confidence, s.confidence)
            out[-1].flags = sorted(set(out[-1].flags) | set(s.flags))
            continue
        out.append(s)
    return out


def _majority(votes: list[str]) -> str:
    counts: dict[str, int] = {}
    for v in votes:
        counts[v] = counts.get(v, 0) + 1
    return max(counts.items(), key=lambda kv: (kv[1], len(kv[0])))[0]


def _resolve_overlaps(segs: list[Segment]) -> list[Segment]:
    """把相邻片段的重叠按中点切开。M2 的时间只是采样外推，必须保证不倒挂、不重叠。"""
    for a, b in zip(segs, segs[1:]):
        if b.start < a.end - 1e-6:
            cut = round((b.start + a.end) / 2, 3)
            a.end = max(a.start + 0.05, cut)
            b.start = min(b.end - 0.05, cut)
    return segs


def _to_segment(idx: int, tr: RegionTrack, run: dict, duration: float) -> Segment:
    start = max(0.0, run["start"] - 0.25)
    end = min(duration, run["end"] + 0.25)
    if end - start < 0.2:
        end = min(duration, start + 0.2)
    text = _majority(run["votes"])
    conf = float(np.mean(run["confs"])) if run["confs"] else 0.0
    bbox = _bbox_from_boxes(run.get("boxes") or [], tr.bbox)
    flags: list[str] = []
    if conf < 0.60:
        flags.append("low_conf")
    if end - start < 0.5:
        flags.append("short")
    if run["n"] == 1:
        flags.append("single_sample")
    return Segment(
        segment_id=f"s{idx:04d}",
        track_id=tr.region_id,
        start=round(start, 3),
        end=round(end, 3),
        f0=0,
        f1=0,
        source_text=text,
        source_text_votes=run["votes"],
        lang="zh",
        confidence=round(conf, 4),
        bbox=bbox,
        boundary_source="extrapolated",
        flags=flags,
        provenance={"stage": "s40_segment", "samples": str(run["n"])},
    )
