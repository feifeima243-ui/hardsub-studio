"""译文质量校验：**条数对不代表内容对**。

M4 真实教训：3B 模型把 10 条批次的译文整体下移一行（第 1 条输出的是第 2 条的内容）。
`parse_numbered_reply` 只校验条数，抓不到这种"整批平移"。

检测手段（纯统计，零模型成本）：
1. **长度相关性**：正常译文的字符数应与原文正相关（中译英大致 1:2~1:3）。
   若 `corr(len(src), len(out))` 在某个平移 k≠0 处显著高于 k=0，判定错位；
2. **首条离群**：第 1 条的长度比（out/src）若偏离中位比 2.5 倍以上，而其余条目接近中位，判可疑。

命中后由调用方整批作废、降级为逐条翻译。
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass

from ...subs.metrics import normalize

MAX_SHIFT = 2


@dataclass
class AlignmentVerdict:
    ok: bool
    best_shift: int = 0
    best_corr: float = 0.0
    zero_corr: float = 0.0
    reason: str = ""

    def __bool__(self) -> bool:
        return self.ok


def _corr(a: list[float], b: list[float]) -> float:
    n = min(len(a), len(b))
    if n < 3:
        return 0.0
    a, b = a[:n], b[:n]
    ma, mb = sum(a) / n, sum(b) / n
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    da = sum((x - ma) ** 2 for x in a) ** 0.5
    db = sum((y - mb) ** 2 for y in b) ** 0.5
    if da == 0 or db == 0:
        return 0.0
    return num / (da * db)


def _lengths(texts: list[str]) -> list[float]:
    return [float(len(normalize(t))) for t in texts]


def _median_ratio(srcs: list[float], outs: list[float]) -> float:
    ratios = [o / s for s, o in zip(srcs, outs) if s > 0]
    return statistics.median(ratios) if ratios else 1.0


def check_alignment(
    srcs: list[str],
    outs: list[str],
    *,
    max_shift: int = MAX_SHIFT,
    corr_margin: float = 0.25,
    corr_floor: float = 0.45,
    outlier_factor: float = 2.5,
) -> AlignmentVerdict:
    """返回是否对齐。`best_shift>0` 表示 outs 相对 srcs 向左平移（少了一条在前）。"""
    n = min(len(srcs), len(outs))
    if n < 3:
        return AlignmentVerdict(ok=True, reason="too_few_items")

    ls, lo = _lengths(srcs), _lengths(outs)
    zero = _corr(ls, lo)

    best_k, best_c = 0, zero
    for k in range(1, max_shift + 1):
        # outs 左移：out[i] 对应 src[i+k]
        c_left = _corr(ls[k:], lo[: n - k])
        # outs 右移：out[i] 对应 src[i-k]
        c_right = _corr(ls[: n - k], lo[k:])
        for kk, c in ((k, c_left), (-k, c_right)):
            if c > best_c:
                best_k, best_c = kk, c

    shifted = best_k != 0 and best_c > max(corr_floor, zero + corr_margin)
    if shifted:
        return AlignmentVerdict(
            ok=False,
            best_shift=best_k,
            best_corr=round(best_c, 3),
            zero_corr=round(zero, 3),
            reason=f"疑似整批平移 {best_k:+d} 条（corr {best_c:.2f} vs 对齐时 {zero:.2f}）",
        )

    # 首条离群：第 1 条长度比明显偏离中位比，其余条目却接近中位 → 第 1 条可能是别人的译文
    med = _median_ratio(ls, lo)
    if med > 0 and ls[0] > 0:
        r0 = lo[0] / ls[0]
        rest = [o / s for s, o in zip(ls[1:], lo[1:]) if s > 0]
        if rest:
            med_rest = statistics.median(rest)
            if med_rest > 0 and (r0 > med_rest * outlier_factor or r0 < med_rest / outlier_factor):
                return AlignmentVerdict(
                    ok=False,
                    best_shift=0,
                    best_corr=round(zero, 3),
                    zero_corr=round(zero, 3),
                    reason=f"首条长度比 {r0:.2f} 远离中位比 {med_rest:.2f}，疑似错位",
                )
    return AlignmentVerdict(ok=True, zero_corr=round(zero, 3), reason="ok")
