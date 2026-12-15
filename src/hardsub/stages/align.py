"""S60 align：参考掩膜存在度（v4）+ ASR 兜底 + 空格恢复 + 时间轴 QC。

算法演进（每一版都留痕，便于回溯为什么这么选）：

- **v1**：覆盖率进出阈值——背靠背字幕覆盖率始终高，分不开相邻条 → 链式漂移。
- **v3**：junction 处找"掩膜变化最大帧"（max XOR）——修好了 recall，
  但 XOR 峰值落在淡出中段，而人工标注记的是"第一帧不可见" → end 系统性偏晚 0.6~0.8s。
- **v4（当前）**：改用 **参考掩膜存在度**：
  1. 取该条字幕稳定期的中段帧做"参考掩膜"（多数投票）；
  2. 逐帧算 `存在度 = |mask(t) ∩ ref| / |ref|`；
  3. start = 存在度首次连续 `min_run` 帧 ≥ threshold 的位置；end = 反向首个连续 run 的末帧。

  为什么不用裸面积：背靠背换行时上一句的字还在，面积不掉；但"像不像这一条"会掉。
  存在度天然对齐人工语义"能不能看出这条字幕"。

title 完全不进入本阶段（输入/输出双断言）。
"""

from __future__ import annotations

import json
from pathlib import Path

from ..config import AppConfig
from ..contracts.media import VideoMeta
from ..contracts.subtitles import Segment, Subtitles
from ..errors import StageError
from ..orchestrator.stage import Stage, StageContext, StageSpec
from ..subs.spacing import restore_spacing, space_errors
from ..vision.energy import presence_boundaries, segment_reference


class AlignStage(Stage):
    spec = StageSpec(
        id="s60_align",
        title="时间轴对齐（参考掩膜存在度 + ASR + 空格恢复）",
        deps=("s40_segment", "s50_asr"),
        version="4",
        # v4: 参考掩膜存在度替代 max-XOR，解决淡出导致的 end 系统性偏晚
        produces=("segments_final", "qc"),
        validators=(("segments_final", Subtitles),),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {
            "timeline": cfg.timeline.model_dump(mode="json"),
            "asr_model": cfg.asr.model,
        }

    def run(self, ctx: StageContext) -> dict[str, Path]:
        meta = ctx.video_meta()
        if meta is None:
            raise StageError("缺少 probe 产物")
        video = Path(ctx.manifest.input_path)

        src = Subtitles.model_validate_json(
            Path(ctx.upstream["s40_segment"]["segments"]).read_text(encoding="utf-8")
        )
        if any(s.region_type == "title" for s in src.segments):
            raise StageError("align 的输入里出现了 title 片段，说明上游分流有问题")

        transcript = json.loads(Path(ctx.upstream["s50_asr"]["transcript"]).read_text(encoding="utf-8"))
        asr_words = _flatten_words(transcript)

        segs = sorted(src.segments, key=lambda s: s.start)
        if not segs:
            return self._write_empty(ctx, meta)

        fps = ctx.cfg.timeline.energy_fps
        thr = ctx.cfg.timeline.presence_threshold
        min_run = ctx.cfg.timeline.presence_min_run
        n = len(segs)

        spans: list[list[float]] = []
        sources: list[str] = []
        diags: list[dict] = []
        for i, seg in enumerate(segs):
            prev_mid = (segs[i - 1].start + segs[i - 1].end) / 2 if i > 0 else 0.0
            next_mid = (segs[i + 1].start + segs[i + 1].end) / 2 if i + 1 < n else meta.duration_s
            window = (max(0.0, prev_mid), min(meta.duration_s, next_mid))

            ref = segment_reference(video, seg.bbox, seg.start, seg.end, fps=fps)
            if ref is None:
                spans.append([seg.start, seg.end])
                sources.append("extrapolated")
                diags.append({"reason": "no_ref"})
                continue

            s2, e2, diag = presence_boundaries(
                video,
                seg.bbox,
                ref,
                window=window,
                start_hint=seg.start,
                end_hint=seg.end,
                threshold=thr,
                fps=fps,
                min_run=min_run,
            )
            ns = s2 if s2 is not None else seg.start
            ne = e2 if e2 is not None else seg.end
            if ne <= ns + 0.05:
                ns, ne = seg.start, seg.end
                src_tag = "extrapolated"
            elif s2 is None and e2 is None:
                src_tag = "extrapolated"
            else:
                src_tag = "visual"
            spans.append([ns, ne])
            sources.append(src_tag)
            diags.append(diag)

        # ---- ASR 兜底：视觉完全没抓到的一侧，用词边界顶替（受窗口约束）
        for i in range(n):
            if sources[i] != "extrapolated":
                continue
            words = _words_overlapping(asr_words, spans[i][0], spans[i][1])
            if not words:
                continue
            a = max(0.0, min(w["s"] for w in words) - 0.05)
            b = min(meta.duration_s, max(w["e"] for w in words) + 0.05)
            if b > a + 0.05:
                spans[i] = [a, b]
                sources[i] = "asr"

        # ---- 去重叠（相邻按中点切，保持不倒挂）+ 最小时长
        for i in range(1, n):
            if spans[i][0] < spans[i - 1][1] - 1e-6:
                cut = round((spans[i][0] + spans[i - 1][1]) / 2, 3)
                spans[i - 1][1] = max(spans[i - 1][0] + 0.05, cut)
                spans[i][0] = min(spans[i][1] - 0.05, cut)
        min_dur = ctx.cfg.timeline.min_duration_s
        for i in range(n):
            if spans[i][1] - spans[i][0] < min_dur:
                spans[i][1] = min(meta.duration_s, spans[i][0] + min_dur)

        # ---- 写回 + 空格恢复
        refined: list[Segment] = []
        ops_total = 0
        for i, seg in enumerate(segs):
            words = _words_overlapping(asr_words, spans[i][0], spans[i][1])
            if ctx.cfg.timeline.spacing_cjk_latin:
                text, ops = restore_spacing(seg.source_text, [w["w"] for w in words])
                ops_total += len(ops)
            else:
                text, ops = seg.source_text, []
            seg.start = round(spans[i][0], 3)
            seg.end = round(max(spans[i][0] + 0.05, spans[i][1]), 3)
            seg.source_text = text
            seg.translated_text = None
            seg.boundary_source = sources[i]  # type: ignore[assignment]
            seg.flags = sorted(set(f for f in seg.flags if f != "single_sample"))
            if ops:
                seg.provenance["spacing_ops"] = ",".join(ops)
            if diags[i].get("presence_max") is not None:
                seg.provenance["presence_max"] = str(diags[i]["presence_max"])
            refined.append(seg)

        out = Subtitles(video=VideoMeta.model_validate(meta.model_dump(mode="json")), segments=refined)
        assert all(s.region_type != "title" for s in out.segments), "align 输出混入了 title"

        sp = ctx.path("segments/segments_final.json")
        sp.write_text(out.model_dump_json(indent=2), encoding="utf-8")

        issues = out.timeline_issues()
        qc = {
            "n_segments": len(out.segments),
            "issues": issues,
            "n_issues": len(issues),
            "n_title_in_output": sum(1 for s in out.segments if s.region_type == "title"),
            "spacing_ops": ops_total,
            "space_errors_before": sum(space_errors(s.source_text) for s in src.segments),
            "space_errors_after": sum(space_errors(s.source_text) for s in out.segments),
            "boundary_source": _count(out.segments, "boundary_source"),
            "presence_threshold": thr,
            "presence_min_run": min_run,
            "asr_words": len(asr_words),
        }
        qp = ctx.write_json("segments/segments_final.qc.json", qc)

        ctx.log(
            f"对齐完成: {len(out.segments)} 段；边界来源 {qc['boundary_source']}；"
            f"阈值 {thr} (min_run={min_run})；时间轴问题 {len(issues)}"
        )
        return {"segments_final": sp, "qc": qp}

    def _write_empty(self, ctx: StageContext, meta) -> dict[str, Path]:
        out = Subtitles(video=VideoMeta.model_validate(meta.model_dump(mode="json")), segments=[])
        sp = ctx.path("segments/segments_final.json")
        sp.write_text(out.model_dump_json(indent=2), encoding="utf-8")
        qp = ctx.write_json("segments/segments_final.qc.json", {"n_segments": 0, "issues": []})
        return {"segments_final": sp, "qc": qp}


def _flatten_words(transcript: dict) -> list[dict]:
    out: list[dict] = []
    for seg in transcript.get("segments") or []:
        for w in seg.get("words") or []:
            out.append({"w": w["w"], "s": float(w["s"]), "e": float(w["e"])})
    return out


def _words_overlapping(words: list[dict], start: float, end: float) -> list[dict]:
    return [w for w in words if w["e"] >= start - 0.05 and w["s"] <= end + 0.05]


def _count(segs: list[Segment], attr: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for s in segs:
        v = str(getattr(s, attr))
        out[v] = out.get(v, 0) + 1
    return out
