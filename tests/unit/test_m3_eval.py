"""M3 评估链路测试：SRT 解析/生成、文本指标、时间轴匹配。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from hardsub.subs.metrics import cer, levenshtein, normalize, wer  # noqa: E402
from hardsub.subs.srt import SrtCue, format_srt, parse_srt, sec_to_ts  # noqa: E402

SAMPLE = """1
00:00:00,500 --> 00:00:02,000
第一行字幕

2
00:00:02,100 --> 00:00:04,000
第二行
跨行文本
"""


def test_parse_srt_basic() -> None:
    cues = parse_srt(SAMPLE)
    assert len(cues) == 2
    assert cues[0].start == pytest.approx(0.5)
    assert cues[0].end == pytest.approx(2.0)
    assert cues[0].text == "第一行字幕"
    assert cues[1].text == "第二行\n跨行文本"


def test_parse_srt_with_bom_and_crlf() -> None:
    raw = "\ufeff" + SAMPLE.replace("\n", "\r\n")
    cues = parse_srt(raw)
    assert len(cues) == 2


def test_parse_srt_dot_decimal() -> None:
    cues = parse_srt("1\n00:00:01.250 --> 00:00:02.500\n文本\n")
    assert cues[0].start == pytest.approx(1.25)
    assert cues[0].end == pytest.approx(2.5)


def test_parse_srt_without_index() -> None:
    cues = parse_srt("00:00:01,000 --> 00:00:02,000\n无序号\n")
    assert len(cues) == 1
    assert cues[0].text == "无序号"


def test_parse_srt_skips_garbage_block() -> None:
    cues = parse_srt("这不是字幕\n\n1\n00:00:01,000 --> 00:00:02,000\n真字幕\n")
    assert len(cues) == 1


def test_format_srt_roundtrip() -> None:
    cues = [SrtCue(1, 0.5, 2.0, "第一行"), SrtCue(2, 2.1, 4.0, "第二行\n跨行")]
    again = parse_srt(format_srt(cues))
    assert len(again) == 2
    assert again[1].text == "第二行\n跨行"
    assert again[0].start == pytest.approx(0.5)


def test_sec_to_ts() -> None:
    assert sec_to_ts(0) == "00:00:00,000"
    assert sec_to_ts(3661.5) == "01:01:01,500"


def test_levenshtein_and_cer() -> None:
    assert levenshtein("abc", "abc") == 0
    assert levenshtein("abc", "abd") == 1
    assert cer("你好世界", "你好世芥") == pytest.approx(0.25)


def test_cer_normalized_ignores_space_and_punct() -> None:
    assert cer("这是 Mixed Line 2026", "这是MixedLine2026") == pytest.approx(0.0)
    assert normalize("你好，世界！ ") == "你好世界"


def test_wer_basic() -> None:
    assert wer("blue sapphire ring", "blue sapphire ring") == 0.0
    # 删掉一个词 = 1 次编辑 / 3 个参考词
    assert wer("blue sapphire ring", "blue ring") == pytest.approx(1 / 3)


def test_iou_and_match() -> None:
    from eval_timeline import _iou, match

    assert _iou(0, 2, 1, 3) == pytest.approx(1 / 3)
    gt = [{"start": 0.0, "end": 2.0, "text": "甲"}, {"start": 3.0, "end": 5.0, "text": "乙"}]
    pred = [{"start": 0.1, "end": 2.1, "text": "甲"}, {"start": 3.0, "end": 5.0, "text": "乙"}]
    pairs, missed, extra = match(gt, pred, 0.3)
    assert len(pairs) == 2
    assert missed == [] and extra == []


def test_match_reports_missed_and_extra() -> None:
    from eval_timeline import match

    gt = [{"start": 0.0, "end": 2.0, "text": "甲"}, {"start": 10.0, "end": 12.0, "text": "乙"}]
    pred = [{"start": 0.1, "end": 2.0, "text": "甲"}, {"start": 20.0, "end": 22.0, "text": "丙"}]
    pairs, missed, extra = match(gt, pred, 0.3)
    assert len(pairs) == 1
    assert missed == [1]
    assert extra == [1]


def test_timeline_health_counts_issues() -> None:
    from eval_timeline import timeline_health

    cues = [
        {"start": 0.0, "end": 2.0, "text": "甲"},
        {"start": 1.5, "end": 3.0, "text": "乙"},
        {"start": 4.0, "end": 4.0, "text": ""},
    ]
    h = timeline_health(cues)
    assert h["overlap"] == 1
    assert h["inverted"] == 1
    assert h["empty"] == 1


def test_cer_with_space_differs_from_no_space() -> None:
    from eval_timeline import cer_with_space

    ref = "这是 Mixed Line"
    hyp = "这是Mixed Line"
    assert cer(ref, hyp, use_normalize=True) == pytest.approx(0.0)   # 去空格后一致
    assert cer_with_space(ref, hyp) > 0.0                            # 保留空格则不同


def test_space_need_and_boundaries() -> None:
    from eval_timeline import need_spaces, space_boundaries

    assert need_spaces("这是Mixed文字") == 2
    assert space_boundaries("这是 Mixed 文字") == 2
    assert space_boundaries("这是Mixed文字") == 0


def test_srt_to_gt_frames_inclusive() -> None:
    import srt_to_gt

    gt = srt_to_gt.build_gt(
        Path(__file__).parent / "dummy.srt", video="x.mp4", fps=30.0, source="human"
    ) if False else None
    # 直接构造解析结果，避免依赖临时文件
    from hardsub.subs.srt import SrtCue

    cues = [SrtCue(1, 1.0, 2.0, "纯中文"), SrtCue(2, 2.5, 3.5, "价格Price 1280RMB")]
    tmp = Path(__file__).parent / "_tmp_gt.srt"
    from hardsub.subs.srt import format_srt

    tmp.write_text(format_srt(cues), encoding="utf-8")
    try:
        doc = srt_to_gt.build_gt(tmp, video="x.mp4", fps=30.0, source="human")
    finally:
        tmp.unlink(missing_ok=True)

    assert doc["schema_version"] == 1
    assert doc["n_segments"] == 2
    assert doc["n_mixed"] == 1
    seg = doc["segments"][0]
    assert seg["start_frame"] == 30 and seg["end_frame"] == 60
    assert seg["start"] == pytest.approx(1.0)
    assert seg["normalized_text"] == "纯中文"
    mixed = doc["segments"][1]
    assert mixed["is_mixed"] is True
    assert "Price" in mixed["normalized_text"]
