"""ASS 生成与 StyleHint 映射的单元测试（不需要 ffmpeg）。"""

from __future__ import annotations

import pytest

from hardsub.contracts.subtitles import BBox, Segment, StyleHint
from hardsub.subs.ass import (
    alignment_from_bbox,
    build_ass,
    fontsize_from_glyph,
    hex_to_ass_color,
    style_from_hint,
)


def test_hex_to_ass_is_bgr() -> None:
    # #RRGGBB → &HBBGGRR：红色 #FF0000 应变成 &H0000FF
    assert hex_to_ass_color("#FF0000") == "&H000000FF"
    assert hex_to_ass_color("#0000FF") == "&H00FF0000"
    assert hex_to_ass_color("#FFFFFF") == "&H00FFFFFF"


def test_hex_to_ass_with_alpha() -> None:
    assert hex_to_ass_color("#00FF00", alpha=0x80) == "&H8000FF00"


def test_hex_rejects_bad_format() -> None:
    with pytest.raises(ValueError):
        hex_to_ass_color("red")


def test_fontsize_from_glyph() -> None:
    # 34px 墨迹 ≈ 40px em
    assert fontsize_from_glyph(34) == 40
    assert fontsize_from_glyph(10) >= 8


def test_alignment_bottom_center() -> None:
    bbox = BBox(x=200, y=980, w=320, h=36)  # 720x1280 画面底部居中
    assert alignment_from_bbox(bbox, 720, 1280) == 2


def test_alignment_top_left() -> None:
    bbox = BBox(x=10, y=40, w=120, h=30)
    assert alignment_from_bbox(bbox, 720, 1280) == 7


def test_style_from_hint_maps_fields() -> None:
    hint = StyleHint(
        text_color="#FFFFFF", outline_color="#101010", outline_px=2.0, shadow_px=3.0,
        glyph_height_px=34, box_width_px=494,
    )
    st = style_from_hint(hint, width=720, height=1280, bbox=BBox(x=100, y=960, w=494, h=60), font_name="Noto Serif CJK SC")
    assert st.font_name == "Noto Serif CJK SC"
    assert st.font_size == 40
    assert st.primary == "&H00FFFFFF"
    assert st.outline == pytest.approx(2.0)
    assert st.shadow == pytest.approx(3.0)


def test_style_without_hint_still_valid() -> None:
    st = style_from_hint(None, width=720, height=1280, bbox=BBox(x=0, y=900, w=100, h=30), font_name="X")
    assert st.font_size > 0
    assert st.name == "Default"


def _seg(sid: str, start: float, end: float, text: str) -> Segment:
    return Segment(
        segment_id=sid, track_id="r00", start=start, end=end, f0=0, f1=0,
        source_text=text, translated_text=text, bbox=BBox(x=100, y=980, w=400, h=36), confidence=0.9,
    )


def test_build_ass_structure() -> None:
    ass = build_ass([_seg("s0001", 1.0, 2.5, "Hello world")], width=720, height=1280, font_name="Noto Sans CJK SC")
    assert "[Script Info]" in ass
    assert "PlayResX: 720" in ass
    assert "PlayResY: 1280" in ass
    assert "Style: Default,Noto Sans CJK SC" in ass
    assert "Dialogue: 0,0:00:01.00,0:00:02.50" in ass
    assert "\\pos(" in ass
    assert "Hello world" in ass


def test_build_ass_multiline_uses_hard_break() -> None:
    seg = _seg("s0001", 0.0, 1.0, "line1\nline2")
    ass = build_ass([seg], width=720, height=1280, font_name="X")
    assert "line1\\Nline2" in ass


def test_build_ass_multiple_events() -> None:
    ass = build_ass([_seg("s0001", 0, 1, "a"), _seg("s0002", 1, 2, "b")], width=720, height=1280, font_name="X")
    assert ass.count("Dialogue:") == 2
