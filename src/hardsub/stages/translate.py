"""S70 translate：把字幕翻成英文，产出 segments_tgt.json + tgt.srt。

设计要点：
- **按批翻译 + 单条重试**：LLM 偶尔会合并/拆分条目，`parse_numbered_reply` 会拦下，
  这一批失败就降级为逐条翻，避免"一条坏回复毁掉整批"；
- **fallback 链**：首选后端不可用时按 `translate.fallback_chain` 降级，
  最后一级是 passthrough（原样输出），但**必须打 flag**，不允许静默产出中文成片；
- **内容缓存**：key = 文本+语种+模型+prompt 版本+术语表哈希，改一句只重翻一句。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from ..backends.translate import TranslateItem, TranslationCache, chunk_items, context_for, glossary_hash
from ..backends.translate.quality import check_alignment
from ..backends.translate.base import TokenUsage, estimate_cost
from ..backends.translate.registry import build_chain, load_glossary
from ..config import AppConfig
from ..contracts.subtitles import Subtitles
from ..contracts.media import VideoMeta
from ..contracts.subtitles import Segment, Subtitles
from ..errors import HsrError, StageError
from ..orchestrator.stage import Stage, StageContext, StageSpec
from ..subs.srt import SrtCue, save_srt

_CJK_CHAR = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


class TranslateStage(Stage):
    spec = StageSpec(
        id="s70_translate",
        title="翻译（zh→en，Ollama / 降级链）",
        deps=("s60_align",),
        version="2",   # v2: 无字幕视频不再中断流水线，产出空字幕继续
        heavy=True,
        produces=("segments_tgt", "tgt_srt", "report"),
        validators=(("segments_tgt", Subtitles),),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {
            "translate": [
                cfg.translate.backend,
                cfg.translate.target_lang,
                cfg.translate.batch_size,
                cfg.translate.context_lines,
                cfg.translate.max_chars_per_line,
                cfg.translate.fallback_chain,
                cfg.translate.ollama.model,
                cfg.translate.timeout_s,
            ]
        }

    def run(self, ctx: StageContext) -> dict[str, Path]:
        meta = ctx.video_meta()
        if meta is None:
            raise StageError("缺少 probe 产物")
        src = Subtitles.model_validate_json(
            Path(ctx.upstream["s60_align"]["segments_final"]).read_text(encoding="utf-8")
        )
        tcfg = ctx.cfg.translate
        if not src.segments:
            # 没有检测到硬字幕（例如无字幕的下载视频）：不应让整条流水线失败。
            # 产出空字幕并继续，让后续 S80~S120 正常收尾（成片=原画面，QC 正常出报告）。
            ctx.log("[告警] 未检测到任何硬字幕，跳过翻译（将产出无字幕成片）")
            out = Subtitles(video=src.video, segments=[])
            sp = ctx.path("segments/segments_tgt.json")
            sp.write_text(out.model_dump_json(indent=2), encoding="utf-8")
            srt_path = save_srt([], ctx.path("subs/tgt.srt"))
            usage_obj = TokenUsage()
            model_used = (
                tcfg.ollama.model if tcfg.backend == "ollama"
                else tcfg.openai_compat.model if tcfg.backend == "openai_compat"
                else tcfg.backend
            )
            cost = estimate_cost(model_used, usage_obj)
            stp = ctx.write_json("translate/translate_stats.json", {
                "backend": "skipped-empty", "model": model_used,
                "usage": usage_obj.to_dict(), "cost": cost,
            })
            report = {
                "backend": "skipped-empty", "usage": usage_obj.to_dict(), "cost": cost,
                "stats": str(stp), "model": tcfg.ollama.model, "target": tcfg.target_lang,
                "n_segments": 0, "n_cached": 0, "n_translated": 0, "n_failed": 0,
                "n_untranslated": 0, "cache_hit_rate": 0.0, "elapsed_s": 0.0,
                "avg_batch_s": None, "max_chars": tcfg.max_chars_per_line, "glossary_terms": 0,
                "failures": [], "backend_errors": [], "degraded_to_passthrough": False, "flags": {},
            }
            rp = ctx.write_json("translate/report.json", report)
            return {"segments_tgt": sp, "tgt_srt": srt_path, "report": rp}
        glossary = load_glossary(tcfg.glossary_path)
        ghash = glossary_hash(glossary)
        cache = TranslationCache(ctx.run_dir / "translate" / "cache.json")

        items = [
            TranslateItem(
                segment_id=s.segment_id,
                text=s.source_text,
                start=s.start,
                end=s.end,
                max_chars=tcfg.max_chars_per_line or None,
            )
            for s in src.segments
        ]

        results: dict[str, str] = {}
        cached_flags: dict[str, bool] = {}
        missing: list[int] = []
        for i, it in enumerate(items):
            key = TranslationCache.make_key(
                it.text, src=tcfg.source_lang, tgt=tcfg.target_lang,
                model=tcfg.ollama.model, glossary_hash=ghash,
                backend=tcfg.backend, endpoint=tcfg.ollama.endpoint,
            )
            hit = cache.get(key) if tcfg.cache else None
            if hit is not None:
                results[it.segment_id] = hit
                cached_flags[it.segment_id] = True
            else:
                missing.append(i)

        chain = build_chain(tcfg, glossary=glossary)
        backend = None
        used_backend = "cache-only"
        failures: list[str] = []
        elapsed = 0.0
        batch_times: list[float] = []

        backend_errors: list[str] = []
        if missing:
            backend = None
            for cand in chain:
                ok, why = cand.available()
                if ok:
                    ctx.log(f"后端 {cand.name}: 可用 - {why}")
                    backend = cand
                    used_backend = cand.name
                    break
                # 不可用必须显式可见：之前只打 INFO，用户完全看不出"为什么没翻译"
                backend_errors.append(f"{cand.name}: {why}")
                ctx.log(f"[错误] 后端 {cand.name} 不可用：{why}")
            if backend is None:
                raise HsrError(
                    "所有翻译后端都不可用：\n  " + "\n  ".join(backend_errors)
                    + "\n请确认 `ollama serve` 在运行，并已 `ollama pull <模型>`。"
                )
            if used_backend == "passthrough":
                ctx.log(
                    "[告警] 翻译服务异常：真实翻译后端均不可用，当前为「未翻译直出」模式"
                    "（成片会保留原文字幕）。"
                )

            try:
                pending = [items[i] for i in missing]
                for batch in chunk_items(pending, tcfg.batch_size):
                    ctx_text = context_for(pending, pending.index(batch[0]), tcfg.context_lines)
                    t0 = time.perf_counter()
                    try:
                        outs = backend.translate(batch, context=ctx_text)
                    except HsrError as exc:
                        ctx.log(f"[错误] 批翻译失败（{len(batch)} 条），降级单条：{exc}")
                        outs = []
                        for single in batch:
                            try:
                                outs.append(backend.translate([single])[0])
                            except HsrError as exc2:  # noqa: PERF203
                                failures.append(f"{single.segment_id}: {exc2}")
                                ctx.log(f"[错误] 单条翻译失败 {single.segment_id}：{exc2}")
                                outs.append(single.text)
                    # 条数对不代表内容对：整批平移时直接作废，改逐条
                    verdict = check_alignment([it.text for it in batch], outs)
                    if not verdict.ok:
                        ctx.log(f"批次疑似错位：{verdict.reason} → 整批作废，改逐条翻译")
                        outs = []
                        for single in batch:
                            try:
                                outs.append(backend.translate([single])[0])
                            except HsrError as exc2:  # noqa: PERF203
                                failures.append(f"{single.segment_id}: {exc2}")
                                ctx.log(f"[错误] 单条翻译失败 {single.segment_id}：{exc2}")
                                outs.append(single.text)

                    # 方案 B：批结果里检出中文 → 该条单独重翻（batch_size=1），仍失败才记 failure
                    for k, (it, out) in enumerate(zip(batch, outs)):
                        if not _looks_untranslated(out, tcfg.target_lang):
                            continue
                        try:
                            retry = backend.translate([it])[0]
                        except HsrError:
                            retry = out
                        if not _looks_untranslated(retry, tcfg.target_lang):
                            outs[k] = retry
                            ctx.log(f"单条重翻成功: {it.segment_id}")
                        else:
                            failures.append(f"{it.segment_id}: 重翻后仍含中文")
                    batch_times.append(time.perf_counter() - t0)
                    for it, out in zip(batch, outs):
                        # 术语表兜底：模型把中文术语原样留在英文句子里（如 "by 石榴石?"）
                        # 术语表是确定性的，直接按表替换，比再问一次模型更可靠
                        out = _apply_glossary(out, _glossary_for(tcfg.target_lang, glossary))
                        results[it.segment_id] = out
                        cached_flags[it.segment_id] = False
                    elapsed += batch_times[-1]
                    ctx.log(f"翻译 {len(results)}/{len(items)} 条（批次 {len(batch)} 条，{batch_times[-1]:.1f}s）")

                if tcfg.cache:
                    for it in items:
                        if it.segment_id in results and not cached_flags.get(it.segment_id):
                            key = TranslationCache.make_key(
                                it.text, src=tcfg.source_lang, tgt=tcfg.target_lang,
                                model=tcfg.ollama.model, glossary_hash=ghash,
                                backend=tcfg.backend, endpoint=tcfg.ollama.endpoint,
                            )
                            cache.put(key, results[it.segment_id])
                    cache.save()
            finally:
                for cand in chain:
                    cand.close()

        # ---- 写回 + QC
        tgt_segments: list[Segment] = []
        untranslated = 0
        for s in src.segments:
            text = results.get(s.segment_id, s.source_text)
            s.translated_text = text
            if _looks_untranslated(text, tcfg.target_lang):
                s.flags = sorted(set(s.flags + ["untranslated"]))
                untranslated += 1
            if s.segment_id in {f.split(":")[0] for f in failures}:
                s.flags = sorted(set(s.flags + ["translation_failed"]))
            if used_backend == "passthrough":
                s.flags = sorted(set(s.flags + ["passthrough"]))
            tgt_segments.append(s)

        out = Subtitles(video=VideoMeta.model_validate(meta.model_dump(mode="json")), segments=tgt_segments)
        sp = ctx.path("segments/segments_tgt.json")
        sp.write_text(out.model_dump_json(indent=2), encoding="utf-8")

        srt_path = save_srt(
            [SrtCue(index=i, start=s.start, end=s.end, text=s.render_text) for i, s in enumerate(out.segments, 1)],
            ctx.path("subs/tgt.srt"),
        )

        # ---- Token 统计与成本预估（云端按 usage，Ollama 按 prompt_eval_count/eval_count）
        usage = getattr(backend, "usage", None)
        usage_obj = usage if usage is not None else TokenUsage()
        model_used = (
            tcfg.ollama.model if used_backend == "ollama"
            else tcfg.openai_compat.model if used_backend == "openai_compat"
            else used_backend
        )
        cost = estimate_cost(model_used, usage_obj)
        stats_payload = {
            "backend": used_backend,
            "model": model_used,
            "usage": usage_obj.to_dict(),
            "cost": cost,
        }
        stp = ctx.write_json("translate/translate_stats.json", stats_payload)
        if usage_obj.total_tokens:
            if cost["known"]:
                ctx.log(
                    f"[统计] Tokens 输入 {usage_obj.prompt_tokens} / 输出 {usage_obj.completion_tokens}"
                    f"（共 {usage_obj.total_tokens}），预估 ${cost['usd']:.4f} ≈ ¥{cost['cny']:.4f}"
                )
            else:
                ctx.log(
                    f"[统计] Tokens 输入 {usage_obj.prompt_tokens} / 输出 {usage_obj.completion_tokens}"
                    f"（共 {usage_obj.total_tokens}）；本地模型不计费"
                )
        else:
            ctx.log("[统计] 本次没有产生 token 消耗（全部命中缓存或未调用模型）")

        report = {
            "backend": used_backend,
            "usage": usage_obj.to_dict(),
            "cost": cost,
            "stats": str(stp),
            "model": tcfg.ollama.model,
            "target": tcfg.target_lang,
            "n_segments": len(items),
            "n_cached": sum(1 for v in cached_flags.values() if v),
            "n_translated": len(results) - sum(1 for v in cached_flags.values() if v),
            "n_failed": len(failures),
            "n_untranslated": untranslated,
            "cache_hit_rate": round(cache.hit_rate, 3),
            "elapsed_s": round(elapsed, 2),
            "avg_batch_s": round(sum(batch_times) / len(batch_times), 2) if batch_times else None,
            "max_chars": tcfg.max_chars_per_line,
            "glossary_terms": len(glossary),
            "failures": failures[:10],
            "backend_errors": backend_errors,
            "degraded_to_passthrough": used_backend == "passthrough",
            "flags": _flag_counts(out.segments),
        }
        rp = ctx.write_json("translate/report.json", report)

        ctx.log(
            f"翻译完成: {report['n_translated']} 新增 / {report['n_cached']} 缓存命中，"
            f"后端 {used_backend}，耗时 {report['elapsed_s']}s，"
            f"未译 {untranslated} 条，失败 {report['n_failed']} 条"
        )
        if used_backend == "passthrough" or untranslated:
            ctx.log(
                f"[错误] 本次翻译未成功：后端={used_backend}，未译 {untranslated} 条，"
                f"失败 {report['n_failed']} 条。请检查翻译服务后再重跑（或先修好 Ollama）。"
            )
        return {"segments_tgt": sp, "tgt_srt": srt_path, "report": rp}


def _glossary_for(target_lang: str, glossary: dict[str, str]) -> dict[str, str]:
    """术语表是 zh→en 写的；反向翻译时要用 en→zh 的映射。"""
    if target_lang != "zh":
        return glossary
    return {v: k for k, v in glossary.items()}


def _apply_glossary(text: str, glossary: dict[str, str]) -> str:
    """把译文里残留的中文术语按术语表替换成英文（长词优先，避免子串误伤）。"""
    if not text or not glossary:
        return text
    out = text
    for zh in sorted(glossary, key=len, reverse=True):
        if zh and zh in out:
            out = out.replace(zh, glossary[zh])
    return out


def _looks_chinese(text: str) -> bool:
    """是否含中文字符。"""
    return bool(_CJK_CHAR.search(text or ""))


_LATIN_WORD = __import__("re").compile(r"[A-Za-z]{2,}")


def _looks_untranslated(text: str, target_lang: str) -> bool:
    """译文是否"没有真的翻译"。

    zh→en：还含中文 → 没翻；
    en→zh：完全不含中文、且有英文单词 → 没翻（纯数字/品牌名不算）。
    """
    if target_lang == "zh":
        return bool(_LATIN_WORD.search(text or "")) and not _CJK_CHAR.search(text or "")
    return _looks_chinese(text)


def _flag_counts(segs: list[Segment]) -> dict[str, int]:
    out: dict[str, int] = {}
    for s in segs:
        for f in s.flags:
            out[f] = out.get(f, 0) + 1
    return out
