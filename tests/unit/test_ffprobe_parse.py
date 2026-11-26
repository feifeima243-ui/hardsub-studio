from __future__ import annotations

import json
from pathlib import Path

import pytest

from hardsub.media.ffprobe import parse_video_meta

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "probe_jewelry1.json"


@pytest.fixture(scope="module")
def raw() -> dict:
    # PS 写出的文件可能带 BOM，用 utf-8-sig 读
    return json.loads(FIXTURE.read_text(encoding="utf-8-sig"))


def test_parse_real_vertical_video(raw: dict) -> None:
    meta = parse_video_meta(raw, "1.mp4")
    assert meta.display_width == 720
    assert meta.display_height == 1280
    assert meta.is_portrait is True
    assert meta.video.codec_name == "hevc"
    assert meta.video.pix_fmt == "yuv420p"
    assert meta.fps == pytest.approx(30.0)
    assert meta.frame_count == 846
    assert meta.duration_s == pytest.approx(28.21, abs=0.01)
    assert meta.has_audio is True
    assert meta.audio is not None
    assert meta.audio.codec_name == "aac"
    assert meta.audio.channels == 2
    assert meta.rotation == 0


def test_parse_rotation_swaps_display_dims() -> None:
    raw = {
        "format": {"duration": "5.0", "size": "1000", "format_name": "mov,mp4"},
        "streams": [
            {
                "codec_type": "video",
                "index": 0,
                "codec_name": "h264",
                "width": 1920,
                "height": 1080,
                "avg_frame_rate": "30/1",
                "side_data_list": [{"side_data_type": "Display Matrix", "rotation": -90}],
            }
        ],
    }
    meta = parse_video_meta(raw, "x.mp4")
    assert meta.rotation == 270
    assert (meta.display_width, meta.display_height) == (1080, 1920)


def test_parse_no_audio_stream() -> None:
    raw = {
        "format": {"duration": "3.0", "size": "10", "format_name": "matroska"},
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "vp9",
                "width": 640,
                "height": 360,
                "r_frame_rate": "25/1",
            }
        ],
    }
    meta = parse_video_meta(raw, "x.mkv")
    assert meta.has_audio is False
    assert meta.audio is None
    assert meta.fps == pytest.approx(25.0)


def test_parse_missing_stream_raises() -> None:
    with pytest.raises(ValueError, match="no video stream"):
        parse_video_meta({"format": {}, "streams": []}, "x.mp4")
