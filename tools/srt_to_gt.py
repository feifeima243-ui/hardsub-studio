"""SRT -> gt.json（人工标注 GT 的结构化版本）。

为什么要转：SRT 只有时间轴和文本，没有帧号、没有"规范化文本"、
也没法区分"原样文本"和"补好空格的文本"。评估需要这些，所以定一个 JSON schema。

字段约定（与人工标注规范一致）：
- ``start_frame`` / ``end_frame`` **含首含尾**；``start = start_frame / fps``（3 位小数）；
- ``raw_text`` 忠实画面原样（不补标点、不改错别字）；
- ``normalized_text``：纯中文时 = raw_text；含混排时用 ``restore_spacing`` 先生成，再人工修正；
- ``source``：生成出来的是 ``draft``，人工标注完应改为 ``human``；
  eval 见到 ``draft`` 会拒绝把它当正式验收（避免"拿预测当 GT"）。
- 只标 subtitle；中部大字标题不进该文件。

用法：
    python tools/srt_to_gt.py --srt runs/m3_a/subs/src.srt --video 2.mp4 --fps 30 --out tests/fixtures/gt/2.mp4.gt.json
    python tools/srt_to_gt.py --srt X.srt --run-dir runs/m3_a --out Y.gt.json   # fps 从 run 里读
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hardsub.subs.spacing import restore_spacing  # noqa: E402
from hardsub.subs.srt import load_srt  # noqa: E402

SCHEMA_VERSION = 1


def _fps_from_run(run_dir: Path) -> float:
    meta = run_dir / "stages" / "s00_probe" / "meta.json"
    if not meta.exists():
        raise SystemExit(f"找不到 {meta}，请用 --fps 显式指定")
    return float(json.loads(meta.read_text(encoding="utf-8"))["fps"])


def build_gt(
    srt_path: Path,
    *,
    video: str,
    fps: float,
    source: str = "draft",
    annotator: str = "",
    notes: str = "",
) -> dict:
    cues = load_srt(srt_path)
    segments = []
    for i, cue in enumerate(cues, 1):
        raw = cue.text.replace("\r", "")
        start_frame = int(round(cue.start * fps))
        end_frame = int(round(cue.end * fps))
        # 含首含尾：至少 1 帧
        end_frame = max(end_frame, start_frame + 1)
        start = round(start_frame / fps, 3)
        end = round(end_frame / fps, 3)
        mixed = any(ch.isascii() and ch.isalnum() for ch in raw) and any(not ch.isascii() for ch in raw)
        if mixed:
            normalized, _ops = restore_spacing(raw, None)
        else:
            normalized = raw
        segments.append(
            {
                "index": i,
                "start_frame": start_frame,
                "end_frame": end_frame,
                "start": start,
                "end": end,
                "raw_text": raw,
                "normalized_text": normalized,
                "region_type": "subtitle",
                "notes": "",
                "is_mixed": mixed,
            }
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "video": video,
        "fps": fps,
        "source": source,
        "annotator": annotator,
        "annotated_at": datetime.now().isoformat(timespec="seconds"),
        "notes": notes,
        "n_segments": len(segments),
        "n_mixed": sum(1 for s in segments if s["is_mixed"]),
        "segments": segments,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--srt", required=True)
    ap.add_argument("--video", default=None, help="视频文件名，默认取 SRT 的主名")
    ap.add_argument("--fps", type=float, default=None)
    ap.add_argument("--run-dir", default=None)
    ap.add_argument("--out", required=True)
    ap.add_argument("--source", default="draft", choices=["draft", "human"])
    ap.add_argument("--annotator", default="")
    ap.add_argument("--notes", default="")
    args = ap.parse_args()

    srt = Path(args.srt)
    fps = args.fps if args.fps is not None else _fps_from_run(Path(args.run_dir or "."))
    video = args.video or srt.name.replace(".srt", "")

    gt = build_gt(
        srt,
        video=video,
        fps=fps,
        source=args.source,
        annotator=args.annotator,
        notes=args.notes,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(gt, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"{srt} -> {out}")
    print(f"  {gt['n_segments']} 条（混排 {gt['n_mixed']} 条），fps={fps}，source={gt['source']}")
    if gt["source"] == "draft":
        print("  ⚠ 这是 draft：人工核对后请把 source 改成 \"human\"，否则 eval 会拒绝作为正式验收。")
    for s in gt["segments"][:3]:
        print(f"    f{s['start_frame']}-{s['end_frame']}  {s['raw_text']!r}")
        if s["is_mixed"]:
            print(f"      normalized: {s['normalized_text']!r}")


if __name__ == "__main__":
    main()
