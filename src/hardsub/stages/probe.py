"""S00 probe：ffprobe -> VideoMeta。这是整条流水线的地基，也是唯一不依赖模型的阶段。"""

from __future__ import annotations

from pathlib import Path

from ..config import AppConfig
from ..contracts.media import VideoMeta
from ..errors import ToolchainError
from ..media.ffprobe import probe_video
from ..orchestrator.stage import Stage, StageContext, StageSpec
from ..runtime.toolchain import find_ffmpeg


class ProbeStage(Stage):
    spec = StageSpec(
        id="s00_probe",
        title="探测媒体信息",
        deps=(),
        version="2",
        produces=("meta",),
        validators=(("meta", VideoMeta),),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {"video": cfg.video.model_dump(mode="json")}

    def run(self, ctx: StageContext) -> dict[str, Path]:
        tools_dir = Path(ctx.cfg.runtime.tools_dir)
        found = find_ffmpeg(ctx.cfg.runtime.ffmpeg_path, tools_dir)
        if found is None:
            raise ToolchainError(
                "未找到 ffmpeg/ffprobe。先执行: hsr fetch-ffmpeg --allow-network"
            )
        ffprobe = found.probe
        if ffprobe is None:
            raise ToolchainError(f"找不到 ffprobe（与 {found.exe} 同目录）。更换 FFmpeg 构建。")

        meta = probe_video(ctx.manifest.input_path, ffprobe)
        out = ctx.write_json("meta.json", meta)
        ctx.log(
            f"{meta.display_width}x{meta.display_height} @ {meta.fps:g}fps, "
            f"{meta.duration_s:.2f}s, {meta.video.codec_name}, audio={'yes' if meta.has_audio else 'no'}"
        )
        return {"meta": out}
