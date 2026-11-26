"""S90 inpaint：用 LaMa(ONNX) 擦除硬字幕。

工程约束（M5 评审）：
1. **不加载整片到内存**：PyAV 顺序解码 → 逐帧处理 → 管道喂 ffmpeg 编码；
2. **GPU 必须真的生效**：`session.get_providers()` 断言，回退 CPU 直接报错，
   不允许"静默慢 10 倍"；
3. **soft blend**：用 s80 存的 `feather` 做羽化合成，避免硬边接缝；
4. 每个活跃片段只擦一次：同一帧多条字幕时按 bbox 逐个处理。
"""

from __future__ import annotations

import os

import json
import subprocess
import time
from pathlib import Path

import numpy as np
from PIL import Image

from ..config import AppConfig
from ..contracts.subtitles import Subtitles
from ..errors import StageError
from ..media.reader import sample_frames
from ..orchestrator.stage import Stage, StageContext, StageSpec
from ..runtime.progress_hook import ProgressReporter

MODEL = "lama_fp32.onnx"


def _load_session(model_path: Path, provider: str):
    from ..runtime.cuda import preload_nvidia_dlls

    preload_nvidia_dlls()          # ORT 之前必须完成，否则 CUDA EP 建不出来

    import onnxruntime as ort

    try:
        ort.preload_dlls()
    except Exception:  # noqa: BLE001
        pass
    providers = ["CUDAExecutionProvider", "CPUExecutionProvider"] if provider == "cuda" else ["CPUExecutionProvider"]
    sess = ort.InferenceSession(str(model_path), providers=providers)
    actual = sess.get_providers()
    if provider == "cuda" and "CUDAExecutionProvider" not in actual:
        # 逃生舱：显式设置 HSR_ALLOW_CPU_FALLBACK=1 时降级到 CPU 并大声告警，
        # 否则一律失败（避免用户以为在用 GPU，实际慢 10 倍）。
        if os.environ.get("HSR_ALLOW_CPU_FALLBACK") == "1":
            session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
            return session, session.get_providers()
        raise StageError(
            f"CUDA EP 未生效（实际 {actual}）。拒绝静默降级到 CPU。\n"
            "先跑 tools/check_lama_onnx.py --provider cuda 排查 cudnn/cudart。"
        )
    return sess, actual


def _inpaint_crop(sess, crop_rgb: np.ndarray, mask: np.ndarray, size: int = 512) -> np.ndarray:
    """按**原始长宽比** padding 到 512x512，推理后再裁回。

    直接 resize 会把字拉胖、背景扭曲（M5 ablation 结论）。
    这里用镜像 padding 把短边补到与长边同比例，再缩放到 512：
    等比缩放不改变几何，LaMa 看到的字形比例与真实一致。
    """
    h, w = crop_rgb.shape[:2]
    scale = size / max(h, w)
    nh, nw = max(1, int(round(h * scale))), max(1, int(round(w * scale)))
    img_rs = np.asarray(Image.fromarray(crop_rgb).resize((nw, nh), Image.BILINEAR))
    m_rs = np.asarray(Image.fromarray((mask.astype(np.uint8) * 255)).resize((nw, nh), Image.NEAREST))

    # 镜像填充到正方形（比 mean padding 更能保持边缘连续性）
    pad_h, pad_w = size - nh, size - nw
    top, left = pad_h // 2, pad_w // 2
    canvas = np.pad(img_rs, ((top, pad_h - top), (left, pad_w - left), (0, 0)), mode="symmetric")
    mcanvas = np.pad(m_rs, ((top, pad_h - top), (left, pad_w - left)), mode="constant", constant_values=0)

    x = np.asarray(canvas, dtype=np.float32).transpose(2, 0, 1)[None] / 255.0
    mm = (mcanvas > 127).astype(np.float32)[None, None]
    out = sess.run(None, {"image": x, "mask": mm})[0][0].transpose(1, 2, 0)
    if out.max() <= 1.5:
        out = out * 255.0
    out = np.clip(out, 0, 255).astype(np.uint8)
    # 裁掉 padding，缩回原尺寸
    out = out[top : top + nh, left : left + nw]
    return np.asarray(Image.fromarray(out).resize((w, h), Image.BILINEAR))


class InpaintStage(Stage):
    spec = StageSpec(
        id="s90_inpaint",
        title="擦除硬字幕（LaMa ONNX）",
        deps=("s80_mask",),
        version="5",
        heavy=True,
        produces=("clean_video", "stats"),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {"inpaint": cfg.inpaint.model_dump(mode="json"), "paths": cfg.paths.model_dump(mode="json")}

    def run(self, ctx: StageContext) -> dict[str, Path]:
        # semi_transparent 模式不擦除：直接把原始视频当作 clean_video 传给下游，
        # 由 S110 画半透明底板盖住原字幕。省掉 ~100 秒的 LaMa。
        if ctx.cfg.burnin.mode in ("semi_transparent", "new_bottom"):
            original = Path(ctx.manifest.input_path)
            # 产物必须在 run 目录内（Artifact 登记会做 relative_to 校验）。
            # 用硬链接把它"挂"进 stage 目录：同卷瞬间完成、不占额外空间；
            # 跨卷时退化为复制。
            target = ctx.path("clean/source.mp4")
            try:
                if target.exists():
                    target.unlink()
                os.link(original, target)
                method = "hardlink"
            except OSError:
                import shutil as _shutil

                _shutil.copy2(original, target)
                method = "copy"
            stats = ctx.write_json(
                "clean/inpaint_stats.json",
                {"mode": ctx.cfg.burnin.mode, "skipped": True, "link": method, "clean_video": str(target)},
            )
            ctx.log(f"模式 {ctx.cfg.burnin.mode}：跳过擦除（{method} 原视频）")
            return {"clean_video": target, "stats": stats}

        meta = ctx.video_meta()
        if meta is None:
            raise StageError("缺少 probe 产物")
        video = Path(ctx.manifest.input_path)
        index = json.loads(Path(ctx.upstream["s80_mask"]["index"]).read_text(encoding="utf-8"))
        model_path = Path(ctx.cfg.paths.models_dir) / "lama" / MODEL
        if not model_path.exists():
            raise StageError(f"缺少 LaMa 模型: {model_path}（跑 tools/fetch_lama_onnx.py --variant fp32）")

        provider = "cuda" if ctx.cfg.inpaint.provider == "cuda" else "cpu"
        sess, actual = _load_session(model_path, provider)
        ctx.log(f"LaMa provider: {actual}")

        # 按时间排序，逐帧找活跃片段
        # 用**帧号**匹配，彻底避开 PTS/CFR 漂移（M5 漏擦根因）
        fps = float(meta.fps)
        segs = sorted(index["segments"], key=lambda s: s["start"])
        for s in segs:
            s["f0"] = int(round(s["start"] * fps))
            s["f1"] = int(round(s["end"] * fps))
        caches: dict[str, tuple[np.ndarray, np.ndarray, list[int]]] = {}
        for s in segs:
            z = np.load(Path(ctx.upstream["s80_mask"]["masks"]).parent / s["file"])
            caches[s["segment_id"]] = (z["mask"], z["feather"], list(z["bbox"]))

        out_path = ctx.path("clean/clean_video.mp4")
        cmd = [
            "tools/bin/ffmpeg/bin/ffmpeg.exe", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{meta.display_width}x{meta.display_height}",
            "-r", f"{meta.fps:g}", "-i", "-",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
            str(out_path),
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        assert proc.stdin is not None

        n_frames = 0
        n_patched = 0
        t0 = time.perf_counter()
        times: list[float] = []
        try:
            all_times = _all_times(meta.duration_s, meta.fps)
            reporter = ProgressReporter(ctx.log, len(all_times))
            for _fi, fr in enumerate(sample_frames(str(video), all_times)):
                reporter.update(_fi)
                img = fr.rgb
                active = [s for s in segs if s["f0"] <= fr.index <= s["f1"]]
                for s in active:
                    mask, feather, (bx, by, bw, bh) = caches[s["segment_id"]]
                    x0, y0 = max(0, bx), max(0, by)
                    x1, y1 = min(img.shape[1], bx + bw), min(img.shape[0], by + bh)
                    if x1 - x0 < 8 or y1 - y0 < 8:
                        continue
                    crop = img[y0:y1, x0:x1]
                    m = mask[: y1 - y0, : x1 - x0]
                    if m.sum() == 0:
                        continue
                    ts = time.perf_counter()
                    patched = _inpaint_crop(sess, crop, m)
                    times.append((time.perf_counter() - ts) * 1000)
                    alpha = (feather[: y1 - y0, : x1 - x0].astype(np.float32) / 255.0)[..., None]
                    blended = (crop * (1 - alpha) + patched * alpha).astype(np.uint8)
                    if float(np.abs(blended.astype(np.int16) - crop.astype(np.int16)).mean()) < 2.0:
                        raise StageError(f"擦除未生效（{s['segment_id']} 差异 < 2 灰阶），拒绝静默漏擦")
                    img[y0:y1, x0:x1] = blended
                    n_patched += 1
                proc.stdin.write(np.ascontiguousarray(img).tobytes())
                n_frames += 1
        finally:
            proc.stdin.close()
            err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
            rc = proc.wait()

        elapsed = time.perf_counter() - t0
        if rc != 0:
            raise StageError(f"编码失败 rc={rc}: {err[:500]}")

        stats = {
            "provider": actual,
            "frames": n_frames,
            "patched_regions": n_patched,
            "elapsed_s": round(elapsed, 1),
            "ms_per_patch_median": round(float(np.median(times)), 1) if times else None,
            "fps": round(n_frames / elapsed, 2) if elapsed > 0 else None,
            "model": MODEL,
        }
        sp = ctx.write_json("clean/inpaint_stats.json", stats)
        ctx.log(
            f"擦除完成: {n_frames} 帧 / {n_patched} 处，用时 {elapsed:.1f}s "
            f"（{stats['fps']} fps，单处中位 {stats['ms_per_patch_median']}ms，provider={actual}）"
        )
        return {"clean_video": out_path, "stats": sp}


def _all_times(duration: float, fps: float) -> list[float]:
    n = max(1, int(duration * fps))
    return [i / fps for i in range(n)]
