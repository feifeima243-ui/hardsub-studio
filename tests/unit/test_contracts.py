from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from hardsub.contracts import SCHEMA_VERSION, BBox, Segment, StyleHint, Subtitles, VideoMeta
from hardsub.contracts.base import canonical_json
from hardsub.contracts.media import AudioStream, VideoStream


def make_meta() -> VideoMeta:
    return VideoMeta(
        path="demo.mp4",
        container="mov,mp4",
        duration_s=10.0,
        size_bytes=1000,
        video=VideoStream(width=720, height=1280, fps=30.0),
        audio=AudioStream(sample_rate=44100, channels=2),
        has_audio=True,
        display_width=720,
        display_height=1280,
        fps=30.0,
    )


def make_seg(**kw) -> Segment:
    base = dict(
        segment_id="s0001",
        start=1.0,
        end=2.0,
        f0=30,
        f1=60,
        source_text="你好，世界",
        bbox=BBox(x=10, y=10, w=100, h=30),
        confidence=0.9,
    )
    base.update(kw)
    return Segment(**base)


def test_schema_version_is_stable() -> None:
    assert SCHEMA_VERSION == 1
    assert make_meta().schema_version == SCHEMA_VERSION


def test_bbox_geometry() -> None:
    b = BBox(x=100, y=200, w=50, h=20)
    assert (b.x2, b.y2) == (150, 220)
    assert (b.cx, b.cy) == (125.0, 210.0)
    assert b.area == 1000
    assert b.iou(b) == pytest.approx(1.0)

    other = BBox(x=100, y=200, w=50, h=10)
    assert b.iou(other) == pytest.approx(500 / 1000)

    assert BBox(x=10, y=10, w=10, h=10).iou(BBox(x=100, y=100, w=10, h=10)) == 0.0


def test_bbox_expand_and_clamp() -> None:
    b = BBox(x=2, y=2, w=10, h=10)
    assert b.expand(5) == BBox(x=0, y=0, w=20, h=20)
    assert b.expand(0) == b

    clamped = BBox(x=700, y=1270, w=100, h=100).clamp(720, 1280)
    assert clamped.x2 <= 720 and clamped.y2 <= 1280
    assert clamped.w > 0 and clamped.h > 0


def test_bbox_rejects_nonpositive_size() -> None:
    with pytest.raises(ValidationError):
        BBox(x=0, y=0, w=0, h=10)


def test_segment_rejects_bad_timeline() -> None:
    with pytest.raises(ValidationError, match="end"):
        make_seg(start=2.0, end=2.0)
    with pytest.raises(ValidationError, match="f1"):
        make_seg(f0=60, f1=30)


def test_segment_rejects_empty_text() -> None:
    with pytest.raises(ValidationError, match="empty text"):
        make_seg(source_text="   ")


def test_segment_allows_empty_source_when_translated() -> None:
    seg = make_seg(source_text="", translated_text="hello")
    assert seg.render_text == "hello"


def test_segment_rejects_unknown_field() -> None:
    with pytest.raises(ValidationError):
        make_seg(typo_field=1)  # type: ignore[arg-type]


def test_segment_roundtrip() -> None:
    seg = make_seg(translated_text="Hello, world", flags=["low_conf"])
    again = Segment.model_validate(json.loads(seg.model_dump_json()))
    assert again == seg


def test_style_hint_color_must_be_hex() -> None:
    StyleHint(text_color="#FFFFFF", glyph_height_px=28, box_width_px=600)
    with pytest.raises(ValidationError):
        StyleHint(text_color="white", glyph_height_px=28, box_width_px=600)


def test_subtitles_rejects_duplicate_ids() -> None:
    with pytest.raises(ValidationError, match="duplicate"):
        Subtitles(video=make_meta(), segments=[make_seg(), make_seg()])


def test_timeline_issues_detects_overlap_and_short() -> None:
    a = make_seg(segment_id="s0001", start=0.0, end=2.0, f0=0, f1=60)
    b = make_seg(segment_id="s0002", start=1.5, end=1.6, f0=45, f1=48)
    issues = Subtitles(video=make_meta(), segments=[a, b]).timeline_issues()
    assert any("overlap" in i for i in issues)
    assert any("too_short" in i for i in issues)


def test_canonical_json_is_stable() -> None:
    a = {"b": 1, "a": [1, 2]}
    b = {"a": [1, 2], "b": 1}
    assert canonical_json(a) == canonical_json(b)


def test_segment_cps_and_duration() -> None:
    seg = make_seg(translated_text="abcdefghij", start=0.0, end=2.0)
    assert seg.duration == 2.0
    assert seg.cps == pytest.approx(5.0)
