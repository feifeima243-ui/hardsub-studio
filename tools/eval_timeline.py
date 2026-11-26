"""时间轴 + 文本验收评估（GT = 人工标注的 gt.json）。

对齐口径（与验收规范一致）：
- **CER_no_space**：去掉空白/标点后按字符比（中文按字、英文按字符）——主指标；
- **CER_with_space**：保留空格参与比较，用来看"空格是否被正确恢复"；
- **边界误差**：start/end 分别算绝对误差，给中位数与 P95，单位同时给帧与毫秒；
- **时间轴结构**：倒挂 / 重叠 / 空文本；
- **空格正确率**：仅对混排条目，按"需要补空格的边界点"统计 precision / recall。

每条明细都会输出（不只有汇总），便于逐条定位问题。

用法：
    python tools/eval_timeline.py --run-dir runs/m3_b --gt tests/fixtures/gt/1.mp4.gt.json
    python tools/eval_timeline.py --run-dir runs/m3_a --gt ... --which both   # M2 与 M3 同时评
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hardsub.subs.metrics import cer, levenshtein, normalize  # noqa: E402
from hardsub.subs.spacing import CJK_LATIN, LATIN_CJK  # noqa: E402
_CJK_LAT = CJK_LATIN  # (CJK)(latin) 相邻、无空格
CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_LAT_CJK = LATIN_CJK  # (latin)(CJK) 相邻、无空格
# 已正确补空格的形式：CJK 与拉丁之间有空白
_SPACED_CJK_LAT = re.compile(rf"[{CJK}]\s+[A-Za-z0-9]")
_SPACED_LAT_CJK = re.compile(rf"[A-Za-z0-9]\s+[{CJK}]")


# --------------------------------------------------------------------------- 工具


def _segments_path(run: Path, which: str) -> Path | None:
    table = {
        "src": ["stages/s40_segment/segments/segments_src.json", "segments/segments_src.json"],
        "final": ["stages/s60_align/segments/segments_final.json", "segments/segments_final.json"],
    }
    for rel in table.get(which, []):
        p = run / rel
        if p.exists():
            return p
    return None


def _iou(a0: float, a1: float, b0: float, b1: float) -> float:
    inter = max(0.0, min(a1, b1) - max(a0, b0))
    union = max(a1, b1) - min(a0, b0)
    return inter / union if union > 1e-9 else 0.0


def match(gt: list[dict], pred: list[dict], min_iou: float) -> tuple[list[tuple[int, int, float]], list[int], list[int]]:
    pairs: list[tuple[int, int, float]] = []
    used: set[int] = set()
    for gi, g in enumerate(gt):
        best, best_iou = -1, min_iou
        for pi, p in enumerate(pred):
            if pi in used:
                continue
            v = _iou(g["start"], g["end"], p["start"], p["end"])
            if v > best_iou:
                best, best_iou = pi, v
        if best >= 0:
            pairs.append((gi, best, best_iou))
            used.add(best)
    matched = {gi for gi, _, _ in pairs}
    return pairs, [i for i in range(len(gt)) if i not in matched], [i for i in range(len(pred)) if i not in used]


def _pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    k = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[k]


def _agg(vals: list[float]) -> dict:
    if not vals:
        return {"mean": None, "median": None, "p95": None, "max": None, "n": 0}
    return {
        "mean": round(sum(vals) / len(vals), 4),
        "median": round(_pct(vals, 0.5), 4),
        "p95": round(_pct(vals, 0.95), 4),
        "max": round(max(vals), 4),
        "n": len(vals),
    }


def cer_with_space(ref: str, hyp: str) -> float:
    """空格参与比较；只把连续空白压成一个、去首尾。"""
    r = " ".join((ref or "").split())
    h = " ".join((hyp or "").split())
    if not r:
        return 0.0 if not h else 1.0
    return levenshtein(r, h) / len(r)


def space_boundaries(text: str) -> int:
    """统计"已正确补空格"的 CJK↔拉丁 边界点个数（CJK 与拉丁之间有空白）。

    注意：不能用"相邻匹配"来数——补了空格之后它们就不再相邻了，
    必须用 ``[CJK]\\s+[latin]`` 这种"含空白的邻接"形式。
    """
    return len(_SPACED_CJK_LAT.findall(text)) + len(_SPACED_LAT_CJK.findall(text))


def need_spaces(text: str) -> int:
    """统计"需要补空格"的位置：去空格后 CJK 与拉丁相邻的次数。"""
    compact = "".join((text or "").split())
    return len(_CJK_LAT.findall(compact)) + len(_LAT_CJK.findall(compact))


def timeline_health(cues: list[dict]) -> dict:
    inverted = sum(1 for c in cues if c["end"] <= c["start"])
    empty = sum(1 for c in cues if not (c.get("text") or "").strip())
    overlap = 0
    ordered = sorted(cues, key=lambda c: c["start"])
    for a, b in zip(ordered, ordered[1:]):
        if b["start"] < a["end"] - 1e-6:
            overlap += 1
    return {"count": len(cues), "inverted": inverted, "overlap": overlap, "empty": empty}


# --------------------------------------------------------------------------- 主流程


def evaluate(run: Path, gt_path: Path, which: str, fps: float, min_iou: float, allow_draft: bool) -> dict | None:
    sp = _segments_path(run, which)
    if sp is None:
        return None
    data = json.loads(sp.read_text(encoding="utf-8"))
    pred = [{"start": float(s["start"]), "end": float(s["end"]), "text": s["source_text"],
             "region_type": s.get("region_type", "subtitle")} for s in data["segments"]]
    gt_doc = json.loads(gt_path.read_text(encoding="utf-8"))
    if gt_doc.get("schema_version") != 1:
        raise SystemExit(f"{gt_path} schema_version 不是 1")
    if gt_doc.get("source") == "draft" and not allow_draft:
        raise SystemExit(
            f"{gt_path} 的 source 是 draft（由工具生成，未经人工核对），不能作为正式验收。\n"
            "人工标注完成后把 source 改成 \"human\"；仅做功能自检时加 --allow-draft。"
        )
    gt = [s for s in gt_doc["segments"] if s.get("region_type", "subtitle") == "subtitle"]
    fps = float(gt_doc.get("fps") or fps)

    pairs, missed, extra = match(gt, pred, min_iou)

    d_start_ms, d_end_ms, cers, cers_ws, details = [], [], [], [], []
    sp_need = sp_have = sp_got = 0
    for gi, pi, iou in pairs:
        g, p = gt[gi], pred[pi]
        ds_ms = abs(p["start"] - g["start"]) * 1000
        de_ms = abs(p["end"] - g["end"]) * 1000
        c_nospace = cer(g["normalized_text"], p["text"], use_normalize=True)
        c_space = cer_with_space(g["normalized_text"], p["text"])
        is_mixed = bool(g.get("is_mixed")) or need_spaces(g["raw_text"]) > 0

        need = have = got = 0
        if is_mixed:
            need = need_spaces(g["raw_text"])
            have = space_boundaries(p["text"])
            got = min(need, have)
            sp_need += need
            sp_have += have
            sp_got += got

        d_start_ms.append(ds_ms)
        d_end_ms.append(de_ms)
        cers.append(c_nospace)
        cers_ws.append(c_space)
        details.append(
            {
                "gt_index": g["index"],
                "gt_frames": [g["start_frame"], g["end_frame"]],
                "pred_start": round(p["start"], 3),
                "pred_end": round(p["end"], 3),
                "d_start_ms": round(ds_ms, 1),
                "d_end_ms": round(de_ms, 1),
                "d_start_frames": round(ds_ms / 1000 * fps, 2),
                "d_end_frames": round(de_ms / 1000 * fps, 2),
                "iou": round(iou, 3),
                "cer_no_space": round(c_nospace, 4),
                "cer_with_space": round(c_space, 4),
                "mixed": is_mixed,
                "space_need": need,
                "space_have": have,
                "space_got": got,
                "gt_text": g["normalized_text"],
                "pred_text": p["text"],
            }
        )

    precision = (sp_got / sp_have) if sp_have else None
    recall = (sp_got / sp_need) if sp_need else None
    return {
        "which": which,
        "segments_path": str(sp),
        "gt": str(gt_path),
        "gt_source": gt_doc.get("source"),
        "fps": fps,
        "gt_cues": len(gt),
        "pred_cues": len(pred),
        "matched": len(pairs),
        "recall_match": round(len(pairs) / len(gt), 4) if gt else None,
        "missed_gt": [gt[i]["index"] for i in missed],
        "extra_pred": len(extra),
        "boundary": {
            "start_ms": _agg(d_start_ms),
            "end_ms": _agg(d_end_ms),
            "start_frames": _agg([v / 1000 * fps for v in d_start_ms]),
            "end_frames": _agg([v / 1000 * fps for v in d_end_ms]),
        },
        "cer": {
            "no_space": _agg(cers),
            "with_space": _agg(cers_ws),
        },
        "spacing": {
            "need": sp_need,
            "have": sp_have,
            "got": sp_got,
            "precision": round(precision, 4) if precision is not None else None,
            "recall": round(recall, 4) if recall is not None else None,
        },
        "timeline_gt": timeline_health(
            [{"start": s["start"], "end": s["end"], "text": s["raw_text"]} for s in gt]
        ),
        "timeline_pred": timeline_health(pred),
        "details": details,
    }


def _print(r: dict) -> None:
    b, c, s = r["boundary"], r["cer"], r["spacing"]
    print(f"\n== [{r['which']}] {Path(r['segments_path']).name} vs {Path(r['gt']).name} ==")
    print(f"  GT {r['gt_cues']} 条 / 预测 {r['pred_cues']} 条 / 匹配 {r['matched']}（recall {r['recall_match']}）"
          f"  漏检 {len(r['missed_gt'])} {r['missed_gt'][:8]}  多检 {r['extra_pred']}")
    print(f"  边界(帧)  start 中位 {b['start_frames']['median']} / P95 {b['start_frames']['p95']}"
          f"      end 中位 {b['end_frames']['median']} / P95 {b['end_frames']['p95']}")
    print(f"  边界(ms)  start 中位 {b['start_ms']['median']} / P95 {b['start_ms']['p95']}"
          f"      end 中位 {b['end_ms']['median']} / P95 {b['end_ms']['p95']}")
    print(f"  CER       no_space 均值 {c['no_space']['mean']} / 中位 {c['no_space']['median']} / P95 {c['no_space']['p95']}"
          f"      with_space 均值 {c['with_space']['mean']} / 中位 {c['with_space']['median']}")
    if s["need"]:
        print(f"  空格      need {s['need']} / have {s['have']} / got {s['got']}"
              f"      precision {s['precision']} / recall {s['recall']}")
    else:
        print("  空格      本片无混排条目（跳过）")
    print(f"  时间轴    GT {r['timeline_gt']}    预测 {r['timeline_pred']}")
    print("  逐条明细（按 CER 降序，前 8 条）:")
    for d in sorted(r["details"], key=lambda x: -x["cer_no_space"])[:8]:
        print(
            f"    #{d['gt_index']:02d} cer_no_space={d['cer_no_space']:.3f} cer_ws={d['cer_with_space']:.3f} "
            f"d_start={d['d_start_frames']:.1f}f d_end={d['d_end_frames']:.1f}f iou={d['iou']:.2f}"
        )
        print(f"        GT  {d['gt_text']!r}")
        print(f"        预测 {d['pred_text']!r}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--gt", required=True)
    ap.add_argument("--which", default="final", choices=["src", "final", "both"])
    ap.add_argument("--fps", type=float, default=30.0)
    ap.add_argument("--min-iou", type=float, default=0.30)
    ap.add_argument("--save", default=None)
    ap.add_argument("--allow-draft", action="store_true", help="允许用 draft GT 做功能自检（不可作为验收）")
    args = ap.parse_args()

    run = Path(args.run_dir)
    which_list = ["src", "final"] if args.which == "both" else [args.which]
    results = []
    for w in which_list:
        r = evaluate(run, Path(args.gt), w, args.fps, args.min_iou, args.allow_draft)
        if r is None:
            print(f"[{w}] 找不到产物，跳过")
            continue
        results.append(r)
        _print(r)

    if args.save and results:
        Path(args.save).parent.mkdir(parents=True, exist_ok=True)
        payload = results[0] if len(results) == 1 else {"results": results}
        Path(args.save).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入 {args.save}")


if __name__ == "__main__":
    main()
