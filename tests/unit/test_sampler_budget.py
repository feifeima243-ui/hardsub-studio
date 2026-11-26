"""抽帧计划与内存预算。"""

from __future__ import annotations

import pytest

from hardsub.config import AppConfig, load_config
from hardsub.media.sampler import build_plan, dense_windows, grid_times
from hardsub.runtime.budget import (
    FRAME_BUFFER_CEILING_MB,
    FRAME_BUFFER_FLOOR_MB,
    frames_fit,
    resolve_mem_budget,
)


def test_grid_times_count_and_offset() -> None:
    ts = grid_times(10.0, 2.0)
    assert len(ts) == 20
    assert ts[0] == pytest.approx(0.25)  # 取格中点，避开转场帧
    assert ts[-1] == pytest.approx(9.75)


def test_grid_times_empty_on_zero_duration() -> None:
    assert grid_times(0.0, 2.0) == []
    assert grid_times(10.0, 0.0) == []


def test_grid_times_respects_range() -> None:
    ts = grid_times(6.0, 2.0, start=2.0, end=4.0)
    assert all(2.0 <= t < 4.0 for t in ts)
    assert len(ts) == 4


def test_dense_windows_pads_and_dedupes() -> None:
    pts = dense_windows([(5.0, 6.0), (5.5, 6.5)], duration_s=10.0, fine_fps=10.0, pad_s=0.2)
    assert len(pts) == len(set(pts))
    assert pts == sorted(pts)
    assert pts[0] == pytest.approx(4.85)
    assert all(t <= 6.7 for t in pts)


def test_dense_windows_clamped_to_duration() -> None:
    pts = dense_windows([(0.0, 1.0)], duration_s=1.0, fine_fps=10.0, pad_s=5.0)
    assert all(0.0 <= t < 1.0 for t in pts)


def test_build_plan_without_windows_only_coarse() -> None:
    plan = build_plan(12.0, coarse_fps=2.0, fine_fps=12.0)
    assert len(plan.coarse) == 24
    assert plan.fine == []
    assert plan.windows == []


def test_build_plan_with_windows() -> None:
    plan = build_plan(12.0, coarse_fps=2.0, fine_fps=12.0, windows=[(3.0, 4.0)])
    assert plan.fine, "有候选区间时必须产出加密点"
    assert all(2.5 <= p.t <= 4.5 for p in plan.fine)


def test_plan_serialization(tmp_path) -> None:
    plan = build_plan(4.0, coarse_fps=2.0, fine_fps=12.0)
    p = plan.save(tmp_path / "plan.json")
    import json

    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["coarse_fps"] == 2.0
    assert data["coarse_count"] == 8
    assert len(data["coarse"]) == 8


def test_budget_auto_is_bounded() -> None:
    b = resolve_mem_budget(AppConfig())
    assert FRAME_BUFFER_FLOOR_MB <= b.frame_buffer_mb <= FRAME_BUFFER_CEILING_MB
    assert b.source == "auto"


def test_budget_config_override() -> None:
    cfg = load_config(None, ["runtime.frame_buffer_mb=777"])
    b = resolve_mem_budget(cfg)
    assert b.frame_buffer_mb == 777
    assert b.source == "config"


def test_frames_fit_never_zero() -> None:
    assert frames_fit(1, 3840, 2160) == 1


def test_frames_fit_scales() -> None:
    at_720p = frames_fit(1536, 720, 1280)
    at_1080p = frames_fit(1536, 1920, 1080)
    assert at_720p > at_1080p > 0
