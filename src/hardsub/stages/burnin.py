"""S110 burnin：把英文译文烧回视频。

两种重建方式（`burnin.mode`）：

- **inpaint**（默认）：输入是 S90 擦除并合流后的 clean_av，画面上已无中文字幕；
- **semi_transparent**：跳过擦除，直接在英文下方画一块半透明圆角底板盖住原字幕。
  快（跳过 ~100 秒的 LaMa），且没有任何涂抹痕迹；代价是会遮住一小块背景。

音频：**必须显式从源视频 copy 回来**。
早期版本用 rawvideo 管道编码，只产出视频流，导致成片没声音——这是 P0 级缺陷。

输出：除 final.mp4 外，把 src.srt / tgt.srt / qc_report.html 一并复制到 output/，
让"输出文件夹"开箱即用。
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import numpy as np

from ..backends.burner.ass_libass import check_font_selection
from ..config import AppConfig
from ..contracts.subtitles import Subtitles
from ..errors import StageError
from ..orchestrator.stage import Stage, StageContext, StageSpec
from ..subs.ass import build_ass
from ..subs.raster import TextStyle, render_block
from ..subs.srt import SrtCue, save_srt

import re as _re

_CJK_CHAR = _re.compile(r"[\u4e00-\u9fff]")

FFMPEG = "tools/bin/ffmpeg/bin/ffmpeg.exe"
DEFAULT_FAMILY = {"serif": "Times New Roman", "sans": "Arial"}


class BurninStage(Stage):
    spec = StageSpec(
        id="s110_burnin",
        title="烧录英文字幕（inpaint / semi_transparent）",
        deps=("s60_align", "s70_translate", "s100_mux"),
        version="3",
        produces=("final_video", "ass", "burn_stats", "srt_src", "srt_tgt"),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {"burnin": cfg.burnin.model_dump(mode="json"), "fonts": cfg.fonts.model_dump(mode="json")}

    def run(self, ctx: StageContext) -> dict[str, Path]:
        meta = ctx.video_meta()
        if meta is None:
            raise StageError("缺少 probe 产物")

        subs = Subtitles.model_validate_json(
            Path(ctx.upstream["s70_translate"]["segments_tgt"]).read_text(encoding="utf-8")
        )
        source_subs = Subtitles.model_validate_json(
            Path(ctx.upstream["s60_align"]["segments_final"]).read_text(encoding="utf-8")
        )
        original = Path(ctx.manifest.input_path)
        mode = ctx.cfg.burnin.mode
        src_video = original if mode == "semi_transparent" else Path(ctx.upstream["s100_mux"]["clean_av"])

        hint = next((s.style for s in subs.segments if s.style), None)
        glyph = hint.glyph_class if hint else "serif"

        # 译文里仍有中文（翻译降级为 passthrough / 个别术语漏译）时，
        # 必须换用中文字体，否则 Times New Roman 会画出满屏"豆腐块"。
        cjk_text = any(_CJK_CHAR.search(s.render_text or "") for s in subs.segments)
        # 中文字形视觉上比拉丁字母大，目标语言是中文时整体缩小 10%
        font_scale = 0.9 if ctx.cfg.translate.target_lang == "zh" else 1.0
        family = ctx.cfg.burnin.font_family or DEFAULT_FAMILY.get(glyph, "Arial")
        if glyph not in ("serif", "sans"):
            family = DEFAULT_FAMILY["sans"]

        t0 = time.perf_counter()
        flags: list[str] = []
        cjk_font_path: str | None = None
        if cjk_text:
            flags.append("cjk_text_fallback")
            cjk_font_path = _pick_cjk_font()
            family = Path(cjk_font_path).stem if cjk_font_path else family
        backend = "ass_libass" if mode == "inpaint" else "pil_plate"

        ass_path = ctx.path("subs/tgt.ass")
        ass_path.write_text(
            build_ass(
                subs.segments,
                width=meta.display_width,
                height=meta.display_height,
                font_name=family,
                hint=hint,
            ),
            encoding="utf-8",
        )

        chk = None
        if mode == "inpaint":
            chk = check_font_selection(
                FFMPEG, ass_path, family, keep_log=ctx.path("subs/fontselect.log")
            )
            if not chk.ok:
                ctx.log(f"[告警] {chk.detail} → 回退 pil_raster")
                backend = "pil_raster"
                flags.append("font_fallback")
        else:
            flags.append("semi_transparent")
            ctx.log("模式 semi_transparent：跳过擦除，使用半透明底板遮盖原字幕")

        out = ctx.path("output/final.mp4")
        silent = ctx.path("burn/tmp_silent.mp4")

        if backend == "ass_libass":
            cmd = [
                FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src_video),
                "-vf", f"ass='{str(ass_path).replace(chr(92), '/').replace(':', chr(92) + ':')}'",
                "-c:v", "libx264", "-preset", "medium", "-crf", str(ctx.cfg.burnin.crf),
                "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(out),
            ]
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if p.returncode != 0:
                raise StageError(f"烧录用 ffmpeg 失败：{p.stderr[:600]}")
            audio_ok = True
        else:
            _render_frames(
                src_video,
                silent,
                subs.segments,
                meta,
                font_path=cjk_font_path,
                font_scale=font_scale,
                mode=mode,
                bottom_gap=ctx.cfg.burnin.bottom_gap_px,
                plate_color=ctx.cfg.burnin.plate_color,
                use_plate=(mode == "semi_transparent"),
                plate_alpha=ctx.cfg.burnin.plate_alpha,
                plate_radius=ctx.cfg.burnin.plate_radius,
                plate_pad=ctx.cfg.burnin.plate_pad_px,
            )
            # ★ P0：把源视频的音频 copy 回来（之前的版本漏了这一步，成片无声）
            audio_ok = _mux_audio(silent, src_video, out)

        srt_src, srt_tgt = _export_srts(ctx, source_subs, subs)
        _copy_qc_if_any(ctx, out.parent)
        # 再复制一份到 run 根目录的 output/：用户不必记 stage 路径
        publish_dir = _publish_outputs(ctx, out, srt_src, srt_tgt)
        ctx.log(f"最终成片: {publish_dir / 'final.mp4'}")

        elapsed = time.perf_counter() - t0
        stats = {
            "backend": backend,
            "mode": mode,
            "font_family": family,
            "font_ok": bool(chk.ok) if chk else None,
            "font_detail": (chk.detail or "ok") if chk else "semi_transparent",
            "n_segments": len(subs.segments),
            "elapsed_s": round(elapsed, 1),
            "audio_muxed": audio_ok,
            "flags": flags,
            "output": str(out),
            "srt": {"src": str(srt_src), "tgt": str(srt_tgt)},
        }
        sp = ctx.write_json("output/burn_stats.json", stats)
        ctx.log(
            f"烧录完成: mode={mode} backend={backend} 音轨={'已合流' if audio_ok else '源无音轨'} "
            f"用时 {elapsed:.1f}s → {out.name}"
        )
        return {
            "final_video": out,
            "ass": ass_path,
            "burn_stats": sp,
            "srt_src": srt_src,
            "srt_tgt": srt_tgt,
        }


# --------------------------------------------------------------------------- 工具


def _normalize_punct(text: str) -> str:
    """渲染前的轻量规整：`He' s` → `He's`（模型偶发，cache 里也可能存在）。"""
    import re

    # 模型可能输出 ASCII 撇号 ' 或弯引号 U+2019，两种都要处理
    return re.sub("(?<=\\w)['\\u2019\\u02bc]\\s+(?=[A-Za-z])", "'", text or "")


def _hex_rgb(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))


def _mux_audio(video_only: Path, audio_source: Path, out: Path) -> bool:
    """把 audio_source 的音轨合到 video_only 上；无音轨时静默退化为纯视频。

    `-map 1:a:0?` 的 `?` 让"源视频没有音频"变成非致命：不会让整个阶段失败。
    """
    cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(video_only),
        "-i", str(audio_source),
        "-map", "0:v:0", "-map", "1:a:0?",
        "-c:v", "copy", "-c:a", "copy",
        "-movflags", "+faststart",
        str(out),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise StageError(f"音频合流失败：{p.stderr[:600]}")
    if not out.exists() or out.stat().st_size == 0:
        raise StageError("音频合流产物为空")
    return _has_audio(out)


def _has_audio(path: Path) -> bool:
    ffprobe = "tools/bin/ffprobe.exe"
    if not Path(ffprobe).exists():
        ffprobe = "tools/bin/ffmpeg/bin/ffprobe.exe"
    try:
        p = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30,
        )
        return bool(p.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False


def _pick_cjk_font() -> str | None:
    """挑一个存在的中文字体文件；都没有就返回 None（退回默认）。"""
    for candidate in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def _render_frames(
    src: Path,
    out: Path,
    segments,
    meta,
    *,
    font_path: str | None,
    font_scale: float,
    mode: str,
    bottom_gap: int,
    use_plate: bool,
    plate_alpha: int,
    plate_color: str,
    plate_radius: int,
    plate_pad: int,
) -> None:
    """逐帧绘制字幕（可选半透明底板），只输出视频流，音频由 `_mux_audio` 补。"""
    from PIL import Image, ImageDraw

    from ..media.reader import sample_frames
    from ..subs.raster import paste_block

    blocks: dict[str, Image.Image] = {}
    plate_fill: dict[str, tuple[int, int, int, int]] = {}
    plate_rect: dict[str, tuple[int, int, int, int]] = {}
    for s in segments:
        hint = s.style
        glyph_h = hint.glyph_height_px if hint and hint.glyph_height_px else s.bbox.h * 0.92
        fill = _hex_rgb(hint.text_color) if hint else (255, 255, 255)
        style = TextStyle(
            font_path=font_path or r"C:\Windows\Fonts\times.ttf",
            font_size=max(10, int(round(glyph_h / 0.86 * font_scale))),
            fill=fill,
            stroke_width=0,
            shadow_offset=(0, max(1, int(round(0.08 * glyph_h)))),
            shadow_blur=max(1.0, 0.18 * glyph_h),
            shadow_alpha=170,
        )
        text = _normalize_punct(s.render_text)
        block = render_block(text, style)
        blocks[s.segment_id] = block
        # 底板：以 bbox 中心为锚，取"译文图层尺寸"与"原 bbox"的并集
        bw, bh = block.size
        cx, cy = float(s.bbox.cx), float(s.bbox.cy)
        plate_rect[s.segment_id] = (
            int(min(s.bbox.x, cx - bw / 2)),
            int(min(s.bbox.y, cy - bh / 2)),
            int(max(s.bbox.x2, cx + bw / 2)),
            int(max(s.bbox.y2, cy + bh / 2)),
        )
        # 底板颜色由用户指定（默认黑），透明度也是配置项
        plate_fill[s.segment_id] = (*_hex_rgb(plate_color), plate_alpha)

    times = [i / meta.fps for i in range(int(meta.duration_s * meta.fps))]
    cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{meta.display_width}x{meta.display_height}",
        "-r", f"{meta.fps:g}", "-i", "-",
        "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", str(out),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    segs = sorted(segments, key=lambda s: s.start)
    try:
        for fr in sample_frames(str(src), times):
            img = fr.rgb
            active = [s for s in segs if s.start - 0.02 <= fr.t <= s.end + 0.02]
            if use_plate and active:
                frame = Image.fromarray(img).convert("RGBA")
                overlay = Image.new("RGBA", frame.size, (0, 0, 0, 0))
                draw = ImageDraw.Draw(overlay)
                for s in active:
                    rx0, ry0, rx1, ry1 = plate_rect[s.segment_id]
                    x0 = max(0, rx0 - plate_pad)
                    y0 = max(0, ry0 - plate_pad)
                    x1 = min(frame.width, rx1 + plate_pad)
                    y1 = min(frame.height, ry1 + plate_pad)
                    draw.rounded_rectangle(
                        [x0, y0, x1, y1],
                        radius=plate_radius,
                        fill=plate_fill[s.segment_id],
                    )
                frame = Image.alpha_composite(frame, overlay).convert("RGB")
                img = np.asarray(frame)
            for s in active:
                block = blocks[s.segment_id]
                if mode == "new_bottom":
                    # 原字幕保留：英文画在它正下方
                    top_y = int(s.bbox.y2) + bottom_gap
                    if top_y + block.height > img.shape[0]:
                        top_y = max(0, img.shape[0] - block.height - 2)
                    img = paste_block(
                        img,
                        block,
                        top_left=(int(s.bbox.cx - block.width / 2), top_y),
                    )
                else:
                    img = paste_block(
                        img,
                        block,
                        center_x=int(s.bbox.cx),
                        baseline_y=int(s.bbox.cy),
                    )
            proc.stdin.write(np.ascontiguousarray(img).tobytes())
    finally:
        proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
        rc = proc.wait()
    if rc != 0:
        raise StageError(f"PIL 烧录编码失败（rc={rc}）：{err[:500]}")


def _export_srts(ctx: StageContext, source_subs: Subtitles, target_subs: Subtitles) -> tuple[Path, Path]:
    """把中/英字幕导出到 output/，方便用户用记事本或 Subtitle Edit 手改。"""
    out_dir = ctx.path("output/.keep").parent
    src_path = out_dir / "src.srt"
    tgt_path = out_dir / "tgt.srt"

    save_srt(
        [SrtCue(index=i, start=s.start, end=s.end, text=s.source_text) for i, s in enumerate(source_subs.segments, 1)],
        src_path,
    )
    save_srt(
        [SrtCue(index=i, start=s.start, end=s.end, text=s.render_text) for i, s in enumerate(target_subs.segments, 1)],
        tgt_path,
    )
    return src_path, tgt_path


def _publish_outputs(ctx: StageContext, final: Path, srt_src: Path, srt_tgt: Path) -> Path:
    """把成片与字幕再复制到 ``<run>/output/``——用户最容易找到的位置。"""
    target = ctx.run_dir / "output"
    target.mkdir(parents=True, exist_ok=True)
    for src in (final, srt_src, srt_tgt):
        if src.is_file():
            shutil.copy2(src, target / src.name)
    # 顺带把已有的 QC 报告也带上
    for rel in ("stages/s120_qc/qc/qc_report.html", "stages/s120_qc/qc/qc_report.json"):
        qc = ctx.run_dir / rel
        if qc.is_file():
            shutil.copy2(qc, target / qc.name)
    return target


def _copy_qc_if_any(ctx: StageContext, out_dir: Path) -> None:
    """把已存在的 QC 报告一并放进输出目录（重跑时 QC 可能还没生成）。"""
    root = ctx.run_dir
    for rel in ("stages/s120_qc/qc/qc_report.html", "stages/s120_qc/qc/qc_report.json"):
        src = root / rel
        if src.is_file():
            shutil.copy2(src, out_dir / src.name)
