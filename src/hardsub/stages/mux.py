"""S100 mux：把擦除后的视频与原始音轨合流。

只做容器层复封：视频流 `-c:v copy`、音频流 `-c:a copy`，**不重编码**，
避免二次损失和额外耗时。源视频无音轨时直接复制视频流。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from ..config import AppConfig
from ..errors import StageError
from ..orchestrator.stage import Stage, StageContext, StageSpec


class MuxStage(Stage):
    spec = StageSpec(
        id="s100_mux",
        title="合流（擦除视频 + 原音轨）",
        deps=("s90_inpaint",),
        version="1",
        produces=("clean_av",),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {}

    def run(self, ctx: StageContext) -> dict[str, Path]:
        meta = ctx.video_meta()
        if meta is None:
            raise StageError("缺少 probe 产物")
        clean = Path(ctx.upstream["s90_inpaint"]["clean_video"])
        src = Path(ctx.manifest.input_path)
        out = ctx.path("clean/clean_av.mp4")

        cmd = ["tools/bin/ffmpeg/bin/ffmpeg.exe", "-hide_banner", "-loglevel", "error", "-y",
               "-i", str(clean)]
        if meta.has_audio:
            cmd += ["-i", str(src), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "copy"]
        else:
            cmd += ["-map", "0:v:0"]
        cmd += ["-c:v", "copy", "-movflags", "+faststart", str(out)]

        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if p.returncode != 0:
            raise StageError(f"mux 失败（{p.returncode}）:\n{p.stderr[:600]}")
        if not out.exists() or out.stat().st_size == 0:
            raise StageError("mux 产物为空")
        ctx.log(f"合流完成: {out.name} {out.stat().st_size / 1e6:.1f} MB（音轨 {'保留' if meta.has_audio else '无'}）")
        return {"clean_av": out}
