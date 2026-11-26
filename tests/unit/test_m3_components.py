"""M3 组件测试：空格恢复、ASR 结构、能量边界。"""

from __future__ import annotations

import numpy as np
import pytest

from hardsub.backends.asr.base import AsrSegment, AsrWord
from hardsub.subs.spacing import restore_spacing, space_errors


def test_space_between_cjk_and_latin() -> None:
    out, ops = restore_spacing("这是Mixed Line2026测试")
    assert out == "这是 Mixed Line2026 测试"
    assert any(op.startswith("space:") for op in ops)


def test_space_between_digit_and_cjk() -> None:
    out, _ = restore_spacing("价格1280元起")
    assert out == "价格 1280 元起"


def test_protected_token_not_split() -> None:
    out, ops = restore_spacing("用iPhone拍的照片", ["iPhone"])
    assert "iPhone" in out
    assert out == "用 iPhone 拍的照片"
    assert not any(op.startswith("join:") for op in ops)


def test_join_broken_protected_token() -> None:
    # OCR 把 iPhone 拆成 "i Phone"
    out, ops = restore_spacing("用i Phone拍的", ["iPhone"])
    assert "iPhone" in out
    assert any(op.startswith("join:") for op in ops)


def test_no_change_for_pure_chinese() -> None:
    out, ops = restore_spacing("这是纯中文字幕")
    assert out == "这是纯中文字幕"
    assert ops == []


def test_no_change_for_pure_english() -> None:
    out, _ = restore_spacing("Blue Sapphire Ring")
    assert out == "Blue Sapphire Ring"


def test_multiple_spaces_collapsed() -> None:
    out, _ = restore_spacing("这是   Mixed     Line")
    assert "  " not in out


def test_space_errors_counts_boundaries() -> None:
    assert space_errors("这是Mixed") == 1
    assert space_errors("这是 Mixed") == 0


def test_asr_segment_serialization() -> None:
    seg = AsrSegment(
        start=1.0, end=2.0, text="你好世界",
        words=[AsrWord(w="你好", start=1.0, end=1.5), AsrWord(w="世界", start=1.5, end=2.0)],
    )
    d = seg.as_dict()
    assert d["start"] == 1.0
    assert len(d["words"]) == 2
    assert d["words"][0]["w"] == "你好"


def test_boundaries_dataclass_defaults() -> None:
    from hardsub.vision.energy import Boundaries

    b = Boundaries(1.0, 2.0, "visual", 30)
    assert b.source == "visual"
    assert b.n_frames == 30
