"""LaMa ONNX 冒烟测试：验证 M5 擦除核心能跑通，且**不需要 torch**。

做三件事：
1. 打印 ONNX 的输入/输出签名（确认 H/W 是否固定、mask 通道约定）；
2. 用 2.mp4 的真实帧 + 字幕区域合成 mask，跑一次擦除；
3. 输出耗时与 before/after/mask 三张图，便于肉眼判断。

用法：
    python tools/check_lama_onnx.py --video "...2.mp4" --t 8.0
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hardsub.config import load_config  # noqa: E402
from hardsub.media.reader import sample_frames  # noqa: E402
from hardsub.runtime.paths import prepare_env  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default=r"C:\Users\17928\Desktop\tiktok\Jewelry Video\2.mp4")
    ap.add_argument("--t", type=float, default=8.0)
    ap.add_argument("--model", default=None, help="默认讀 paths.download_dir/models/lama/lama.onnx")
    ap.add_argument("--size", type=int, default=512)
    ap.add_argument("--provider", default="cpu", choices=["cpu", "cuda"])
    ap.add_argument("--out", default=".scratch/lama")
    args = ap.parse_args()

    cfg = load_config(None)
    prepare_env(cfg.paths)
    model = Path(args.model) if args.model else Path(cfg.paths.models_dir) / "lama" / "lama.onnx"
    if not model.exists():
        raise SystemExit(f"模型不存在: {model}\n先跑 python tools/fetch_lama_onnx.py")

    import onnxruntime as ort

    print(f"模型: {model}  {model.stat().st_size/1e6:.1f} MB")
    print(f"onnxruntime: {ort.__version__}  providers={ort.get_available_providers()}")

    prov = "CUDAExecutionProvider" if args.provider == "cuda" else "CPUExecutionProvider"
    sess = ort.InferenceSession(str(model), providers=[prov])
    print("\n输入:")
    for i in sess.get_inputs():
        print(f"  {i.name:16s} shape={i.shape} type={i.type}")
    print("输出:")
    for o in sess.get_outputs():
        print(f"  {o.name:16s} shape={o.shape} type={o.type}")

    frame = next(iter(sample_frames(args.video, [args.t])), None)
    if frame is None:
        raise SystemExit("取帧失败")
    h0, w0 = frame.rgb.shape[:2]

    # 合成一个"字幕条"mask（真实场景由 s80_mask 提供）
    mask = np.zeros((h0, w0), dtype=np.uint8)
    y0, y1 = int(h0 * 0.72), int(h0 * 0.80)
    x0, x1 = int(w0 * 0.12), int(w0 * 0.88)
    mask[y0:y1, x0:x1] = 255

    def prep(rgb: np.ndarray, msk: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        img = Image.fromarray(rgb).resize((args.size, args.size), Image.BILINEAR)
        m = Image.fromarray(msk).resize((args.size, args.size), Image.NEAREST)
        arr = np.asarray(img, dtype=np.float32).transpose(2, 0, 1)[None] / 255.0
        msk_arr = (np.asarray(m) > 127).astype(np.float32)[None, None]
        return arr, msk_arr

    img_in, mask_in = prep(frame.rgb, mask)
    feeds = {}
    ins = sess.get_inputs()
    feeds[ins[0].name] = img_in
    if len(ins) > 1:
        feeds[ins[1].name] = mask_in

    # 预热
    sess.run(None, feeds)
    times = []
    for _ in range(3):
        t0 = time.perf_counter()
        out = sess.run(None, feeds)[0]
        times.append((time.perf_counter() - t0) * 1000)
    print(f"\n单帧推理: best {min(times):.0f}ms  med {sorted(times)[1]:.0f}ms  (CPUExecutionProvider)")

    res = out[0].transpose(1, 2, 0)
    if res.max() <= 1.5:
        res = res * 255.0
    res = np.clip(res, 0, 255).astype(np.uint8)
    res_big = np.asarray(Image.fromarray(res).resize((w0, h0), Image.BILINEAR))

    # 只在 mask 内合成，mask 外保留原图（真实流程也是这样）
    m3 = (mask[..., None] > 127).astype(np.float32)
    blended = (frame.rgb * (1 - m3) + res_big * m3).astype(np.uint8)

    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    Image.fromarray(frame.rgb).save(outdir / "before.png")
    Image.fromarray(blended).save(outdir / "after.png")
    Image.fromarray(mask).save(outdir / "mask.png")
    print(f"\n已输出 before/after/mask → {outdir}")
    print(json.dumps({"model_mb": round(model.stat().st_size / 1e6, 1), "cpu_ms_median": round(sorted(times)[1])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
