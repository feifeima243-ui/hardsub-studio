"""M2 组件的单元测试：区域轨迹匹配、片段合并、字体加载断言解析。"""

from __future__ import annotations

import pytest

from hardsub.backends.burner.ass_libass import (
    build_probe_ass,
    normalize_family,
    parse_fontselect,
)
from hardsub.config import RegionsCfg
from hardsub.contracts.regions import RegionIndex, RegionTrack
from hardsub.contracts.subtitles import BBox, Segment
from hardsub.stages.detect import _Track, _build_tracks, _match_score
from hardsub.stages.segment import (
    _dedupe_segments,
    _group_by_time,
    _merge_runs,
    _norm,
    _resolve_overlaps,
    _similar,
)


# --------------------------------------------------------------------------- 区域轨迹


def _box(x: int, y: int, w: int, h: int) -> BBox:
    return BBox(x=x, y=y, w=w, h=h)


def test_match_score_same_line_is_positive() -> None:
    cfg = RegionsCfg()
    a = _box(100, 980, 420, 36)
    b = _box(140, 981, 380, 35)  # 换行后字数变化
    assert _match_score(b, a, cfg) > 0.3


def test_match_score_rejects_far_vertical() -> None:
    cfg = RegionsCfg()
    assert _match_score(_box(100, 400, 300, 36), _box(100, 980, 300, 36), cfg) < 0


def test_match_score_rejects_height_jump() -> None:
    cfg = RegionsCfg()
    assert _match_score(_box(100, 980, 300, 120), _box(100, 980, 300, 30), cfg) < 0


def test_build_tracks_groups_consecutive_frames() -> None:
    cfg = RegionsCfg()
    samples = [
        (0.0, [_box(100, 980, 400, 34)]),
        (0.33, [_box(110, 981, 390, 34)]),
        (0.66, [_box(120, 980, 380, 35)]),
    ]
    tracks = _build_tracks(samples, cfg)
    assert len(tracks) == 1
    assert len(tracks[0].boxes) == 3
    assert tracks[0].max_run(0.33) == 3


def test_build_tracks_splits_simultaneous_lines() -> None:
    cfg = RegionsCfg()
    tracks = _build_tracks([(0.0, [_box(100, 940, 400, 34), _box(100, 1000, 400, 34)])], cfg)
    assert len(tracks) == 2


def test_max_run_breaks_on_gap() -> None:
    tr = _Track([(0.0, _box(0, 0, 10, 10)), (3.0, _box(0, 0, 10, 10))])
    assert tr.max_run(0.33) == 1


# --------------------------------------------------------------------------- 片段合并


def test_norm_strips_punctuation_and_space() -> None:
    assert _norm("你好，世界！ ") == "你好世界"


def test_similar_handles_containment() -> None:
    assert _similar("九月生辰石", "九月生辰石\n九月生辰石") >= 0.9
    assert _similar("完全不同的文本", "另一句话") < 0.5


def test_group_by_time_merges_lines_and_dedupes() -> None:
    recs = [
        {"t": 1.00, "bbox": [0, 100, 10, 10], "text": "第一行", "conf": 0.9},
        {"t": 1.02, "bbox": [0, 130, 10, 10], "text": "第二行", "conf": 0.8},
        {"t": 1.03, "bbox": [0, 130, 10, 10], "text": "第二行", "conf": 0.85},
    ]
    out = _group_by_time(recs)
    assert len(out) == 1
    assert out[0][1] == ["第一行", "第二行"], "重复识别应被去掉"


def test_merge_runs_looks_back_two() -> None:
    grouped = [
        (0.0, ["A行"], [0.9], [[10, 100, 80, 20]]),
        (1.0, ["B行"], [0.9], [[10, 100, 80, 20]]),
        (2.0, ["A行"], [0.9], [[10, 100, 80, 20]]),  # 过渡帧后又回到 A
    ]
    runs = _merge_runs(grouped, threshold=0.75)
    assert len(runs) == 2
    assert runs[0]["votes"] == ["A行", "A行"]


def test_group_by_time_keeps_boxes() -> None:
    recs = [
        {"t": 1.00, "bbox": [10, 100, 80, 20], "text": "第一行", "conf": 0.9},
        {"t": 1.00, "bbox": [10, 130, 60, 20], "text": "第二行", "conf": 0.9},
    ]
    out = _group_by_time(recs)
    assert len(out) == 1
    _, texts, _, boxes = out[0]
    assert len(boxes) == 2
    assert boxes[0] == [10, 100, 80, 20]


def _seg(sid: str, start: float, end: float, text: str) -> Segment:
    return Segment(
        segment_id=sid, track_id="r00", start=start, end=end, f0=0, f1=0,
        source_text=text, bbox=BBox(x=0, y=980, w=400, h=34), confidence=0.9,
    )


def test_dedupe_merges_same_text_overlap() -> None:
    segs = [_seg("s0001", 0.0, 2.0, "同一行"), _seg("s0002", 1.5, 3.0, "同一行")]
    out = _dedupe_segments(segs)
    assert len(out) == 1
    assert out[0].end == pytest.approx(3.0)


def test_dedupe_keeps_different_text() -> None:
    segs = [_seg("s0001", 0.0, 2.0, "第一句"), _seg("s0002", 1.5, 3.0, "第二句")]
    assert len(_dedupe_segments(segs)) == 2


def test_resolve_overlaps_splits_at_midpoint() -> None:
    segs = [_seg("s0001", 0.0, 2.0, "第一句"), _seg("s0002", 1.0, 3.0, "第二句")]
    segs = _resolve_overlaps(segs)
    assert segs[0].end <= segs[1].start
    assert segs[0].end == pytest.approx(1.5)


def test_resolve_overlaps_noop_when_ordered() -> None:
    segs = [_seg("s0001", 0.0, 1.0, "甲"), _seg("s0002", 1.0, 2.0, "乙")]
    before = [(s.start, s.end) for s in segs]
    segs = _resolve_overlaps(segs)
    assert [(s.start, s.end) for s in segs] == before


# --------------------------------------------------------------------------- 字体断言


def test_normalize_family_strips_style_suffixes() -> None:
    assert normalize_family("Noto Serif CJK SC") == normalize_family("NotoSerifCJKSC")
    assert normalize_family("ArialMT") == "arial"
    assert normalize_family("Source Han Sans SC Bold") == normalize_family("Source Han Sans SC")


def test_normalize_family_keeps_serif_vs_sans_distinct() -> None:
    assert normalize_family("Noto Serif CJK SC") != normalize_family("Noto Sans CJK SC")


def test_parse_fontselect_extracts_family() -> None:
    log = (
        "[Parsed_ass_0 @ 000] Using font provider directwrite (with GDI)\n"
        "[Parsed_ass_0 @ 000] fontselect: (HsrProbe 9F3A, 400, 0) -> HsrProbe9F3A, 0, HsrProbe9F3A\n"
    )
    m = parse_fontselect(log)
    assert len(m) == 1
    assert m[0].requested == "HsrProbe 9F3A"
    assert m[0].resolved_family == "HsrProbe9F3A"


def test_parse_fontselect_fallback_to_arial() -> None:
    log = "fontselect: (Noto Serif CJK SC, 400, 0) -> ArialMT, 0, ArialMT"
    m = parse_fontselect(log)
    assert m[0].resolved_family == "ArialMT"
    assert normalize_family(m[0].resolved_family) != normalize_family("Noto Serif CJK SC")


def test_parse_fontselect_empty_log() -> None:
    assert parse_fontselect("") == []


def test_build_probe_ass_contains_family() -> None:
    ass = build_probe_ass("ABC", "Noto Serif CJK SC")
    assert "Noto Serif CJK SC" in ass
    assert "[Events]" in ass


# --------------------------------------------------------------------------- regions 契约


def test_region_index_split() -> None:
    idx = RegionIndex(
        video_width=720, video_height=1280, sample_fps=3.0, n_samples=10,
        tracks=[
            RegionTrack(region_id="r00", region_type="subtitle", bbox=BBox(x=0, y=980, w=400, h=36),
                        median_height=36, t_start=0, t_end=5, n_frames=15, coverage=1.0),
            RegionTrack(region_id="r01", region_type="title", bbox=BBox(x=0, y=400, w=600, h=120),
                        median_height=120, t_start=0, t_end=1, n_frames=3, coverage=1.0),
        ],
    )
    assert len(idx.subtitles()) == 1
    assert len(idx.titles()) == 1
