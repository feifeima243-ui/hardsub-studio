"""S10 extract：音轨、帧时间轴、镜头切分、黑边检测、抽帧计划。

这一阶段的产物全是"后续要反复读的事实"，所以尽量小而结构化，
不产生任何图片/视频（大文件留给 M5 的 clean/ 与 masks/）。
"""

from __future__ import annotations

import json
from pathlib import Path

from ..config import AppConfig
from ..contracts.base import canonical_json
from ..contracts.media import Shot
from ..errors import ToolchainError
from ..media import audio as audio_mod
from ..media.reader import frame_times
from ..media.sampler import build_plan
from ..media.scenes import detect_bars, detect_shots
from ..orchestrator.stage import Stage, StageContext, StageSpec
from ..runtime.budget import frames_fit, resolve_mem_budget
from ..runtime.toolchain import find_ffmpeg


class ExtractStage(Stage):
    spec = StageSpec(
        id="s10_extract",
        title="抽取音轨/帧轴/镜头/黑边",
        deps=("s00_probe",),
        version="1",
        produces=("audio", "frame_index", "shots", "bars", "plan"),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {
            "video": cfg.video.model_dump(mode="json"),
            "ocr_sampling": [cfg.ocr.sample_fps_coarse, cfg.ocr.sample_fps_fine],
            "max_concurrency": cfg.runtime.max_concurrency,
        }

    def run(self, ctx: StageContext) -> dict[str, Path]:
        meta = ctx.video_meta()
        if meta is None:
            raise ToolchainError("缺少 s00_probe 的 meta 产物")
        video = Path(ctx.manifest.input_path)

        tools_dir = Path(ctx.cfg.runtime.tools_dir)
        found = find_ffmpeg(ctx.cfg.runtime.ffmpeg_path, tools_dir)
        if found is None:
            raise ToolchainError("未找到 ffmpeg，请先 hsr fetch-ffmpeg --allow-network")

        budget = resolve_mem_budget(ctx.cfg)
        ctx.log(f"内存预算: {budget.describe()}；可按 {frames_fit(budget.frame_buffer_mb, meta.display_width, meta.display_height)} 帧批量处理")

        # 1) 帧时间轴（只读包，不解码）
        times = frame_times(video)
        fi = ctx.path("frame_index.jsonl")
        with fi.open("w", encoding="utf-8") as fh:
            for i, t in enumerate(times):
                fh.write(json.dumps({"i": i, "t": round(t, 6)}) + "\n")
        ctx.log(f"帧轴: {len(times)} 帧，末帧 {times[-1]:.3f}s" if times else "帧轴: 未读到时间戳")

        # 2) 音轨
        audio_path = ctx.path("audio/source.wav")
        if meta.has_audio:
            audio_mod.extract_audio(video, audio_path, found.exe)
            ctx.log(f"音轨: {audio_mod.probe_audio_duration(audio_path):.2f}s -> {audio_path.name}")
        else:
            audio_path = ctx.write_json("audio/none.json", {"has_audio": False})
            ctx.log("音轨: 源视频无音频流，ASR 阶段将跳过")

        # 3) 镜头切分
        if ctx.cfg.video.scene_detect:
            shots = detect_shots(
                video,
                meta.duration_s,
                sample_fps=ctx.cfg.video.scene_sample_fps,
                threshold=ctx.cfg.video.scene_threshold,
                total_frames=len(times) or None,
            )
        else:
            shots = [Shot(index=0, start_s=0.0, end_s=meta.duration_s, f0=0, f1=max(0, len(times) - 1))]
        shots_path = ctx.write_json("shots.json", {"shots": [s.model_dump(mode="json") for s in shots]})
        ctx.log(f"镜头: {len(shots)} 个")

        # 4) 黑边
        if ctx.cfg.video.crop_black_bars:
            bars = detect_bars(
                video, found.exe, width=meta.video.width, height=meta.video.height
            )
        else:
            from ..media.scenes import BarInfo

            bars = BarInfo(note="配置关闭了黑边检测")
        bars_path = ctx.write_json("bars.json", bars.as_dict())
        ctx.log(f"黑边: {bars.as_dict()}")

        # 5) 抽帧计划（M1 只有粗扫；细扫的 windows 由 M2 提供）
        plan = build_plan(
            meta.duration_s,
            coarse_fps=ctx.cfg.ocr.sample_fps_coarse,
            fine_fps=ctx.cfg.ocr.sample_fps_fine,
            windows=None,
        )
        plan_path = plan.save(ctx.path("plan.json"))
        ctx.log(f"抽帧计划: 粗扫 {len(plan.coarse)} 点 @ {plan.coarse_fps:g}fps")

        return {
            "audio": audio_path,
            "frame_index": fi,
            "shots": shots_path,
            "bars": bars_path,
            "plan": plan_path,
        }
