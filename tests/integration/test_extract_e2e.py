"""集成测试：用 ffmpeg 现场生成 2 秒测试片，跑 probe + extract 全流程。

没有 ffmpeg 就跳过（M0 的 fetch-ffmpeg 是显式动作，CI 里可能没装）。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from hardsub.config import load_config
from hardsub.orchestrator import RunOptions, Runner
from hardsub.runtime.toolchain import find_ffmpeg
from hardsub.stages import registry

ROOT = Path(__file__).resolve().parents[2]


def _ffmpeg() -> Path | None:
    found = find_ffmpeg(None, ROOT / "tools")
    return found.exe if found and found.probe else None


@pytest.fixture(scope="module")
def tiny_video(tmp_path_factory) -> Path:
    ffmpeg = _ffmpeg()
    if ffmpeg is None:
        pytest.skip("本机没有可用的 ffmpeg/ffprobe")
    out = tmp_path_factory.mktemp("media") / "tiny.mp4"
    cmd = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=2",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
        str(out),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        pytest.skip(f"生成测试片失败: {p.stderr[:200]}")
    return out


@pytest.mark.integration
def test_probe_and_extract_end_to_end(tiny_video: Path, tmp_path: Path) -> None:
    cfg = load_config(ROOT / "configs" / "default.yaml")
    run_dir = tmp_path / "run"
    pipeline = registry.build_pipeline(cfg)
    runner = Runner(cfg, run_dir, pipeline, RunOptions(only={"s00_probe", "s10_extract"}))
    runner.prepare(str(tiny_video))
    res = runner.run()

    assert res.outcomes["s00_probe"] == "done"
    assert res.outcomes["s10_extract"] == "done"

    meta = json.loads((run_dir / "stages" / "s00_probe" / "meta.json").read_text(encoding="utf-8"))
    assert meta["display_width"] == 320
    assert meta["has_audio"] is True

    rows = (run_dir / "stages" / "s10_extract" / "frame_index.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) >= 15  # 2s @10fps

    shots = json.loads((run_dir / "stages" / "s10_extract" / "shots.json").read_text(encoding="utf-8"))
    assert len(shots["shots"]) >= 1
    assert shots["shots"][0]["start_s"] == 0.0

    bars = json.loads((run_dir / "stages" / "s10_extract" / "bars.json").read_text(encoding="utf-8"))
    assert "applied" in bars

    plan = json.loads((run_dir / "stages" / "s10_extract" / "plan.json").read_text(encoding="utf-8"))
    assert plan["coarse_fps"] == 3.0  # M2 起默认 3fps
    assert plan["coarse_count"] == 6  # 2s @3fps

    assert (run_dir / "stages" / "s10_extract" / "audio" / "source.wav").exists()


@pytest.mark.integration
def test_second_run_is_cached(tiny_video: Path, tmp_path: Path) -> None:
    cfg = load_config(ROOT / "configs" / "default.yaml")
    run_dir = tmp_path / "run"
    only = {"s00_probe", "s10_extract"}
    for _ in range(2):
        runner = Runner(cfg, run_dir, registry.build_pipeline(cfg), RunOptions(only=only))
        runner.prepare(str(tiny_video))
        res = runner.run()
    assert res.ran == []
    assert set(res.skipped) == only


def test_pipeline_has_m2_stages() -> None:
    pipe = registry.build_pipeline(load_config(ROOT / "configs" / "default.yaml"))
    ids = pipe.ids
    expected = [
        "s00_probe", "s10_extract", "s20_detect", "s30_ocr", "s40_segment",
        "s50_asr", "s60_align", "s70_translate", "s80_mask", "s90_inpaint",
        "s100_mux", "s110_burnin", "s120_qc",
    ]
    for sid in expected:
        assert sid in ids
    # 拓扑顺序：probe 最先，QC 最后，且包含全部 13 个阶段
    order = [s.spec.id for s in pipe.ordered()]
    assert order[0] == "s00_probe"
    assert order[-1] == "s120_qc"
    assert set(order) == set(expected)
    # align 必须依赖 segment 与 asr
    align = pipe.get("s60_align")
    assert set(align.spec.deps) == {"s40_segment", "s50_asr"}
