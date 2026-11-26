"""check_alignment 单元测试：造正常/左移/右移/首条离群四类数据。"""

from __future__ import annotations

from hardsub.backends.translate.quality import check_alignment

SRCS = [
    "难道没有人觉得",
    "石榴石是一个非常完美的宝石吗",
    "这种浓郁的红颜色深邃又透亮",
    "不去跟红宝石比价格",
    "这净度和火彩完完全全在我审美点上",
    "而且红色是最显贵气和高级的颜色",
]

# 用"长度与原文严格正相关"的合成译文，便于构造精确的平移
OK = [f"EN({s})" for s in SRCS]


def test_ok_when_aligned() -> None:
    v = check_alignment(SRCS, OK)
    assert v.ok is True


def test_detects_left_shift() -> None:
    # out[i] 实际是 src[i+1] 的译文（少了一条在最前）→ 左移
    shifted = [f"EN({s})" for s in SRCS[1:]] + ["EN(filler)"]
    v = check_alignment(SRCS, shifted)
    assert v.ok is False
    assert v.best_shift > 0, v.reason


def test_detects_right_shift() -> None:
    # out[i] 实际是 src[i-1] 的译文（多了一条在最前）→ 右移
    shifted = ["EN(filler)"] + [f"EN({s})" for s in SRCS[:-1]]
    v = check_alignment(SRCS, shifted)
    assert v.ok is False
    assert v.best_shift < 0, v.reason


def test_detects_first_item_outlier() -> None:
    # 第 1 条给一个极短译文，其余正常 → 长度比离群
    bad = ["OK"] + OK[1:]
    v = check_alignment(SRCS, bad)
    assert v.ok is False


def test_too_few_items_passes() -> None:
    assert check_alignment(["甲", "乙"], ["A", "B"]).ok is True


def test_uniform_lengths_do_not_false_positive() -> None:
    # 所有长度一样时相关系数无定义，不应误判
    flat_src = ["一二三", "四五六", "七八九", "十十一二"]
    flat_out = ["abc", "def", "ghi", "jkl"]
    assert check_alignment(flat_src, flat_out).ok is True


def test_verdict_bool() -> None:
    v = check_alignment(SRCS, OK)
    assert bool(v) is True
