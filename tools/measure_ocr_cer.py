"""OCR 字符错误率（CER）测量：中文模型对中英混排到底行不行？

M2 交付项④ 的验收工具。做法：
- 用 make_sample.py 生成中英混排样本（已知 GT），逐条取该行中点帧；
- 对整帧跑 OCR（与流水线同一后端、同一参数）；
- 与 GT 行文本对齐后算字符级 CER，并**分别统计纯拉丁字符与纯中日韩字符**。

为什么要分开统计：中文模型（ch_PP-OCRv4_rec）的英文字符来自中文字符集的子集，
英文 CER 高不代表整体不可用；但英文 CER 高会直接影响翻译质量，所以要单独看。

用法：
    python tools/measure_ocr_cer.py --video .scratch/samples/mixed.mp4
    python tools/measure_ocr_cer.py --video X --gt X.gt.json --save .scratch/cer.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hardsub.media.reader import sample_frames  # noqa: E402
from hardsub.subs.metrics import cjk_latin_split, levenshtein  # noqa: E402


def cer(ref: str, hyp: str) -> float:
    ref_n = ref.strip()
    if not ref_n:
        return 0.0
    return levenshtein(ref_n, hyp.strip()) / len(ref_n)


def split_scripts(s: str) -> tuple[str, str]:
    return cjk_latin_split(s)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--gt", default=None, help="make_sample 产出的 .gt.json")
    ap.add_argument("--save", default=None)
    ap.add_argument("--det-limit", type=int, default=736)
    args = ap.parse_args()

    video = Path(args.video)
    gt_path = Path(args.gt) if args.gt else video.with_suffix(video.suffix + ".gt.json")
    gt = json.loads(gt_path.read_text(encoding="utf-8"))

    from hardsub.backends.ocr import RapidOcrBackend

    backend = RapidOcrBackend(det_limit_side_len=args.det_limit, det_limit_type="max")
    print(f"引擎: {backend.versions}")

    rows = []
    for line, (s, e) in zip(gt["lines"], gt["segments"]):
        mid = (s + e) / 2
        frames = list(sample_frames(str(video), [mid]))
        if not frames:
            continue
        found = backend.run(frames[0].rgb)
        # 取与 GT 最像的那条识别结果（避免把水印/标题算进来）
        best = max(found, key=lambda ln: -levenshtein(line, ln.text)) if found else None
        hyp = best.text if best else ""
        cjk_ref, latin_ref = split_scripts(line)
        cjk_hyp, latin_hyp = split_scripts(hyp)
        rows.append(
            {
                "t": round(mid, 2),
                "ref": line,
                "hyp": hyp,
                "conf": round(best.conf, 3) if best else 0.0,
                "cer": round(cer(line, hyp), 4),
                "cer_cjk": round(cer(cjk_ref, cjk_hyp), 4) if cjk_ref else None,
                "cer_latin": round(cer(latin_ref, latin_hyp), 4) if latin_ref else None,
            }
        )
    backend.close()

    print(f"\n{'t':>6} {'cer':>7} {'cjk':>7} {'latin':>7}  ref / hyp")
    for r in rows:
        print(
            f"{r['t']:6.2f} {r['cer']:7.3f} "
            f"{(r['cer_cjk'] if r['cer_cjk'] is not None else float('nan')):7.3f} "
            f"{(r['cer_latin'] if r['cer_latin'] is not None else float('nan')):7.3f}  "
            f"{r['ref']!r} / {r['hyp']!r}"
        )

    def agg(key: str) -> float | None:
        vals = [r[key] for r in rows if r[key] is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    summary = {
        "video": str(video.name),
        "n": len(rows),
        "cer_mean": agg("cer"),
        "cer_cjk_mean": agg("cer_cjk"),
        "cer_latin_mean": agg("cer_latin"),
        "engine": backend.versions,
        "rows": rows,
    }
    print(
        f"\n样本 {summary['n']} 条 | CER 均值 {summary['cer_mean']} | "
        f"中文 {summary['cer_cjk_mean']} | 拉丁 {summary['cer_latin_mean']}"
    )
    if args.save:
        Path(args.save).parent.mkdir(parents=True, exist_ok=True)
        Path(args.save).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 {args.save}")


if __name__ == "__main__":
    main()
