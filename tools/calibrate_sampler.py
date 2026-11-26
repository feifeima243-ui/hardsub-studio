"""抽帧标定：粗扫 fps 到底要多少？

方法（以及它的边界，必须写清楚）：
- 用 12 fps 的"文字像素签名"当 ground truth，把字幕切成"同一行持续出现"的段；
- 一个段算命中，当且仅当该段内至少落进 1 个粗扫采样点；
- 这不是 OCR 召回率，而是**采样覆盖率的上下界估计**：
  它衡量"每条字幕有没有被采到"，不衡量"采到了能不能认对"（那是 M2 的事）。

用法：
    python tools/calibrate_sampler.py -i video.mp4
    python tools/calibrate_sampler.py -i video.mp4 --band 0.66:0.86 --fine 12 --out .scratch/calib
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hardsub.media.reader import sample_frames  # noqa: E402
from hardsub.vision.textmask import (  # noqa: E402
    Band,
    coverage,
    mask_signature,
    signature_change,
    text_mask,
)


def parse_band(spec: str) -> Band:
    y0, y1 = (float(v) for v in spec.split(":"))
    return Band("calib", y0, y1)


def collect(video: str, band: Band, fps: float, max_dim: int) -> tuple[list[float], np.ndarray, np.ndarray, float]:
    import av

    with av.open(video) as c:
        dur = float(c.duration) / 1e6 if c.duration else 0.0
    n = max(1, int(dur * fps))
    times = [(i + 0.5) / fps for i in range(n)]

    ts: list[float] = []
    covs: list[float] = []
    chgs: list[float] = []
    prev = None
    t0 = time.perf_counter()
    for fr in sample_frames(video, times, max_dim=max_dim):
        m = text_mask(band.crop(fr.rgb))
        sig = mask_signature(m)
        ts.append(fr.t)
        covs.append(coverage(m))
        chgs.append(signature_change(prev, sig) if prev is not None else 0.0)
        prev = sig
    elapsed = time.perf_counter() - t0
    return ts, np.array(covs), np.array(chgs), elapsed


def build_segments(
    ts: list[float], cov: np.ndarray, chg: np.ndarray, *, cov_thr: float, chg_thr: float, min_dur: float, fps: float
) -> list[tuple[float, float]]:
    segs: list[tuple[float, float]] = []
    start: float | None = None
    prev_t = ts[0] if ts else 0.0
    for t, c, d in zip(ts, cov, chg):
        present = c >= cov_thr
        if present:
            if start is None:
                start = t
            elif d >= chg_thr:
                segs.append((start, prev_t))
                start = t
        else:
            if start is not None:
                segs.append((start, prev_t))
                start = None
        prev_t = t
    if start is not None:
        segs.append((start, prev_t))

    step = 1.0 / fps
    cleaned: list[tuple[float, float]] = []
    for s, e in segs:
        end = min(e + step, ts[-1] + step) if ts else e
        if end - s >= min_dur:
            cleaned.append((round(s, 3), round(end, 3)))
    return cleaned


def grid(duration: float, fps: float) -> list[float]:
    n = max(1, int(duration * fps))
    return [(i + 0.5) / fps for i in range(n)]


def hits_for(segments: list[tuple[float, float]], points: list[float]) -> tuple[int, list[int]]:
    missed: list[int] = []
    for i, (s, e) in enumerate(segments):
        if not any(s <= p < e for p in points):
            missed.append(i)
    return len(segments) - len(missed), missed


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("-i", "--input", required=True)
    ap.add_argument("--band", default="0.66:0.86", help="字幕带（画面高度比例 y0:y1）")
    ap.add_argument("--fine", type=float, default=12.0, help="ground truth 采样率")
    ap.add_argument("--sweep", default="1,2,3,4,6", help="待比较的粗扫 fps")
    ap.add_argument("--cov-thr", type=float, default=0.006)
    ap.add_argument("--chg-thr", type=float, default=0.30)
    ap.add_argument("--min-dur", type=float, default=0.20)
    ap.add_argument("--max-dim", type=int, default=0, help="降采样上限（0=原分辨率）")
    ap.add_argument("--out", default=".scratch/calib")
    ap.add_argument(
        "--gt",
        default=None,
        help="已知标准答案 JSON（make_sample.py 会生成）；给了就直接用它，跳过启发式分割",
    )
    args = ap.parse_args()

    band = parse_band(args.band)
    print(f"视频: {Path(args.input).name}")
    print(f"字幕带: y {band.y0:.0%}~{band.y1:.0%}   GT 采样率: {args.fine:g}fps")

    if args.gt:
        gt = json.loads(Path(args.gt).read_text(encoding="utf-8"))
        dur = max(e for _, e in gt["segments"])
        segs = [(float(s), float(e)) for s, e in gt["segments"]]
        print(f"GT 来源: {args.gt}（{len(segs)} 段，每段约 {gt.get('line_duration')}s）—— 不依赖启发式分割")
        rows = []
        for fps in [float(v) for v in args.sweep.split(",")]:
            pts = grid(dur, fps)
            hit, missed = hits_for(segs, pts)
            rate = hit / len(segs) if segs else 1.0
            rows.append({"fps": fps, "points": len(pts), "hit": hit, "missed": missed, "rate": rate})
            print(
                f"  粗扫 {fps:>4g} fps: 采样点 {len(pts):>3}  命中 {hit}/{len(segs)} = {rate:.1%}"
                + ("" if not missed else f"  漏 {len(missed)} 段，例如 {[segs[i] for i in missed[:3]]}")
            )
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / f"calib_{Path(args.input).stem}.json").write_text(
            json.dumps({"video": str(Path(args.input).resolve()), "gt": str(args.gt), "sweep": rows}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        rec = next((r["fps"] for r in rows if r["rate"] >= 0.99), None)
        print(f"\n建议: 粗扫 fps >= {rec if rec else '所有候选都漏'}")
        return

    ts, cov, chg, elapsed = collect(args.input, band, args.fine, args.max_dim)
    if not ts:
        print("没有解码到任何帧")
        return
    dur = ts[-1] + 1.0 / args.fine
    n_pixels = int(args.max_dim**2) if args.max_dim else 0
    print(f"GT 采样: {len(ts)} 帧，覆盖 {dur:.2f}s，耗时 {elapsed:.2f}s ({len(ts) / elapsed:.1f} fps)")
    print(f"覆盖率: min={cov.min():.4f} p50={np.median(cov):.4f} p95={np.percentile(cov, 95):.4f} max={cov.max():.4f}")
    print(f"变化率: p50={np.median(chg):.3f} p90={np.percentile(chg, 90):.3f} p99={np.percentile(chg, 99):.3f}")

    segs = build_segments(ts, cov, chg, cov_thr=args.cov_thr, chg_thr=args.chg_thr, min_dur=args.min_dur, fps=args.fine)
    durs = np.array([e - s for s, e in segs]) if segs else np.array([0.0])
    print()
    print(f"GT 字幕段: {len(segs)} 条，时长 min={durs.min():.2f}s p50={np.median(durs):.2f}s max={durs.max():.2f}s")
    print("前 8 段: " + ", ".join(f"{s:.2f}-{e:.2f}" for s, e in segs[:8]))

    rows = []
    for fps in [float(v) for v in args.sweep.split(",")]:
        pts = grid(dur, fps)
        hit, missed = hits_for(segs, pts)
        rate = hit / len(segs) if segs else 1.0
        rows.append({"fps": fps, "points": len(pts), "hit": hit, "missed": missed, "rate": rate})
        print(f"  粗扫 {fps:>4g} fps: 采样点 {len(pts):>3}  命中 {hit}/{len(segs)} = {rate:.1%}" + ("" if not missed else f"  漏: {[segs[i] for i in missed]}"))

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    payload = {
        "video": str(Path(args.input).resolve()),
        "band": [band.y0, band.y1],
        "fine_fps": args.fine,
        "segments": segs,
        "segment_durations": [round(float(d), 3) for d in durs],
        "sweep": [{k: v for k, v in r.items()} for r in rows],
        "signal": {"cov": [round(float(v), 5) for v in cov], "chg": [round(float(v), 4) for v in chg], "t": [round(t, 3) for t in ts]},
        "decode_fps": round(len(ts) / elapsed, 2),
    }
    (out / f"calib_{Path(args.input).stem}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n明细已写入 {out / f'calib_{Path(args.input).stem}.json'}")

    rec = next((r["fps"] for r in rows if r["rate"] >= 0.99), None)
    print(f"\n建议: 粗扫 fps >= {rec if rec else '所有候选都漏'}（以本样本 100% 覆盖为准）")


if __name__ == "__main__":
    main()
