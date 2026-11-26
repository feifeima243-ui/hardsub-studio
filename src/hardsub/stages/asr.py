"""S50 asr：语音识别 + 词级时间戳。

只产"分析用"事实：文本、词边界、耗时、内存峰值。不改任何字幕文本——
M3 的立场是 **ASR 不做时间轴主导**（D2 决策），它负责三件事：
1. 词边界 → 给 s60 做空格恢复与断句参考；
2. 文本 → 给 OCR 结果做交叉校验（M3 只记录，不做自动改写）；
3. 空档兜底 → 画面没检到但 ASR 有明显语音时打 flag（留给 review）。
"""

from __future__ import annotations

import json
from pathlib import Path

from ..backends.asr import build_asr
from ..config import AppConfig
from ..errors import StageError
from ..orchestrator.stage import Stage, StageContext, StageSpec


class AsrStage(Stage):
    spec = StageSpec(
        id="s50_asr",
        title="语音识别（faster-whisper, 词级时间戳）",
        deps=("s10_extract",),
        version="2",
        heavy=True,
        produces=("transcript", "summary"),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {
            "asr": [cfg.asr.model, cfg.asr.compute_type, cfg.asr.language, cfg.asr.beam_size,
                    cfg.asr.vad_filter, cfg.asr.word_timestamps, cfg.asr.hf_endpoint],
            "enabled": cfg.asr.enabled,
        }

    def run(self, ctx: StageContext) -> dict[str, Path]:
        meta = ctx.video_meta()
        if meta is None:
            raise StageError("缺少 probe 产物")

        if not meta.has_audio or not ctx.cfg.asr.enabled:
            reason = "源视频无音轨" if not meta.has_audio else "配置关闭了 ASR"
            ctx.log(f"跳过 ASR：{reason}")
            tp = ctx.write_json("transcript.json", {"segments": [], "meta": {"skipped": reason}})
            return {"transcript": tp, "summary": ctx.write_json("asr_summary.json", {"skipped": reason})}

        audio = Path(ctx.upstream["s10_extract"]["audio"])
        if audio.suffix != ".wav":
            raise StageError(f"音轨产物不是 wav: {audio}")

        backend = build_asr(ctx.cfg.asr)
        segments, info = backend.transcribe(str(audio))

        # faster-whisper 的 segments 是生成器：边消费边按"已转写到的秒数"报进度
        duration = float(meta.duration_s) or 1.0
        collected = []
        for seg in segments:
            collected.append(seg)
            ctx.log(f"PROGRESS: {min(int(seg.end), int(duration))}/{int(duration)}")
        segments = collected

        out = {"segments": [s.as_dict() for s in segments], "meta": info}
        tp = ctx.path("asr/transcript.json")
        tp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

        ctx.log(
            f"ASR: {info['n_segments']} 段 / {info['n_words']} 词，"
            f"{info['elapsed_s']}s（RTF {info['rtf']}），峰值内存 {info['peak_rss_mb']} MB"
        )
        ctx.log(f"模型: {info['model']}/{info['compute_type']}, language={info['language']}")
        return {"transcript": tp, "summary": ctx.write_json("asr/asr_summary.json", info)}
