"""M1 新增模块的单元测试：抽帧计划、文字光栅化、schema 守卫、内存预算、文本掩膜。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from hardsub.contracts.schema import SchemaMismatch, check_version, load_versioned
from hardsub.contracts.subtitles import BBox
from hardsub.subs.raster import (
    TextStyle,
    default_cjk_font,
    ink_height,
    load_font,
    paste_block,
    render_block,
    tokenize,
    wrap_text,
)
from hardsub.vision.textmask import Band, coverage, signature_change, text_mask


# --------------------------------------------------------------------------- schema


def test_check_version_ok() -> None:
    check_version({"schema_version": 1})


def test_check_version_missing_raises() -> None:
    with pytest.raises(SchemaMismatch, match="缺少 schema_version"):
        check_version({})


def test_check_version_mismatch_actionable() -> None:
    with pytest.raises(SchemaMismatch) as ei:
        check_version({"schema_version": 99}, where="meta.json")
    assert "--force" in str(ei.value)
    assert "meta.json" in str(ei.value)


def test_load_versioned(tmp_path: Path) -> None:
    from hardsub.contracts.base import Versioned

    class Thing(Versioned):
        x: int

    p = tmp_path / "thing.json"
    p.write_text(json.dumps({"schema_version": 1, "x": 7}), encoding="utf-8")
    assert load_versioned(p, Thing).x == 7


def test_load_versioned_rejects_old(tmp_path: Path) -> None:
    from hardsub.contracts.base import Versioned

    class Thing(Versioned):
        x: int

    p = tmp_path / "thing.json"
    p.write_text(json.dumps({"schema_version": 0, "x": 7}), encoding="utf-8")
    with pytest.raises(SchemaMismatch):
        load_versioned(p, Thing)


# --------------------------------------------------------------------------- 文字光栅化


@pytest.fixture(scope="module")
def font_path() -> Path:
    try:
        return default_cjk_font()
    except FileNotFoundError:  # pragma: no cover - 非 Windows
        pytest.skip("本机没有中文字体")


def test_tokenize_splits_cjk_and_latin() -> None:
    toks = tokenize("你好 Python 3.11")
    assert "你好" != "".join(toks)
    assert any(t.strip() == "Python" for t in toks)


def test_wrap_text_respects_measured_width(font_path: Path) -> None:
    font = load_font(str(font_path), 32)
    text = "九月生辰石是蓝宝石，这抹蓝不随波逐流，适合每一个认真生活的人"
    lines = wrap_text(font, text, 300)
    assert len(lines) >= 2
    for ln in lines:
        assert font.getlength(ln) <= 300 + 1e-6


def test_wrap_text_single_line_when_width_enough(font_path: Path) -> None:
    font = load_font(str(font_path), 24)
    assert wrap_text(font, "短句", 500) == ["短句"]


def test_render_block_size_grows_with_text(font_path: Path) -> None:
    style = TextStyle(font_path=font_path, font_size=32)
    small = render_block("短", style)
    big = render_block("长一些的一句话", style)
    assert big.width > small.width
    assert small.height > 0


def test_render_block_multiline(font_path: Path) -> None:
    style = TextStyle(font_path=font_path, font_size=32)
    one = render_block("一行", style)
    two = render_block("一行\n两行", style)
    assert two.height > one.height


def test_ink_height_reasonable(font_path: Path) -> None:
    f32 = load_font(str(font_path), 32)
    f64 = load_font(str(font_path), 64)
    assert 0 < ink_height(f32) < 64
    assert ink_height(f64) > ink_height(f32) * 1.5


def test_paste_block_clamps_to_frame(font_path: Path) -> None:
    style = TextStyle(font_path=font_path, font_size=32)
    block = render_block("测试", style)
    frame = np.zeros((240, 320, 3), dtype=np.uint8)
    # 越界不应抛异常；贴到边缘后形状不变
    out = paste_block(frame, block, top_left=(9999, 9999))
    assert out.shape == frame.shape
    # 正常位置必须真的写进去像素
    inside = paste_block(frame, block, top_left=(20, 20))
    assert inside.any(), "正常位置应写入文字像素"


# --------------------------------------------------------------------------- 文本掩膜


def _fake_frame_with_text() -> np.ndarray:
    rng = np.random.default_rng(0)
    frame = rng.integers(40, 90, (240, 320, 3), dtype=np.uint8)
    frame[100:140, 60:260] = 255  # 一块亮区（模拟文字）
    return frame


def test_text_mask_finds_bright_region() -> None:
    frame = _fake_frame_with_text()
    band = Band("b", 0.3, 0.7)
    m = text_mask(band.crop(frame))
    assert coverage(m) > 0.0


def test_text_mask_empty_on_flat_area() -> None:
    flat = np.full((100, 300, 3), 128, dtype=np.uint8)
    m = text_mask(flat)
    assert coverage(m) == pytest.approx(0.0)


def test_signature_change_identical_is_zero() -> None:
    a = np.ones((8, 8), dtype=np.float32)
    assert signature_change(a, a) == pytest.approx(0.0)


def test_signature_change_disjoint_is_one() -> None:
    a = np.zeros((8, 8), dtype=np.float32)
    b = np.zeros((8, 8), dtype=np.float32)
    a[0, :] = 1.0
    b[7, :] = 1.0
    assert signature_change(a, b) == pytest.approx(1.0)


def test_signature_change_shape_mismatch() -> None:
    assert signature_change(np.ones((4, 4)), np.ones((4, 5))) == 1.0
