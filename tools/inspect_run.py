"""查看一个 run 的字幕片段 / 区域轨迹 / OCR 统计。调参时最常用的命令。"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> None:
    run = Path(sys.argv[1] if len(sys.argv) > 1 else "runs/m2_a")
    seg_dir = run / "stages" / "s40_segment" / "segments"
    src = json.loads((seg_dir / "segments_src.json").read_text(encoding="utf-8"))
    print(f"== {run.name}: 字幕片段 {len(src['segments'])} 条 ==")
    for s in src["segments"]:
        print(
            f"  {s['segment_id']} {s['start']:6.2f}-{s['end']:6.2f} [{s['track_id']}] "
            f"conf={s['confidence']:.2f} n={s['provenance'].get('samples')} flags={','.join(s['flags']) or '-'}"
        )
        print(f"      {s['source_text']!r}")

    tp = seg_dir / "segments_title.json"
    if tp.exists():
        titles = json.loads(tp.read_text(encoding="utf-8"))
        print(f"\n== title 片段 {len(titles)} 条（不翻译/不烧录） ==")
        for s in titles:
            print(f"  {s['segment_id']} {s['start']:6.2f}-{s['end']:6.2f} {s['source_text']!r}")

    rj = seg_dir / "rejected.json"
    if rj.exists():
        rej = json.loads(rj.read_text(encoding="utf-8"))["rejected"]
        print(f"\n== 丢弃候选 {len(rej)} 条 ==")
        for r in rej:
            print(f"  {r['reason']}: {r['text']!r} cov={r['coverage']:.2f}")

    rp = run / "stages" / "s20_detect" / "regions.json"
    if rp.exists():
        reg = json.loads(rp.read_text(encoding="utf-8"))
        print(f"\n== 区域轨迹 {len(reg['tracks'])} 条 ==")
        for tr in reg["tracks"]:
            b = tr["bbox"]
            print(
                f"  {tr['region_id']} {tr['region_type']:8s} y={b['y']:4d} h={b['h']:3d} "
                f"t={tr['t_start']:5.2f}-{tr['t_end']:5.2f} n={tr['n_frames']:3d} cov={tr['coverage']:.2f}"
            )

    sp = run / "stages" / "s30_ocr" / "ocr" / "summary.json"
    if sp.exists():
        s = json.loads(sp.read_text(encoding="utf-8"))
        print("\n== OCR ==")
        print(
            f"  扫描 {s['scanned_frames']} 帧，OCR {s['ocr_calls']} 次（{s['ocr_ratio']:.0%}），"
            f"单帧中位 {s['ocr_ms_median']}ms，总 {s['elapsed_s']}s，行数 {s['lines']}"
        )
        print(f"  引擎: {s['engine']}")


if __name__ == "__main__":
    main()
