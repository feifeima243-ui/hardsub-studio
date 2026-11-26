"""缓存机制的行为测试。这是 M0 的核心验收：内容哈希必须既能跳过，也能精确失效。"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from hardsub.config import AppConfig, load_config
from hardsub.orchestrator import Pipeline, RunOptions, Runner
from hardsub.stages.demo import DemoEnrichStage, DemoInputStage, DemoReportStage

ROOT = Path(__file__).resolve().parents[2]


def pipe() -> Pipeline:
    return Pipeline([DemoInputStage(), DemoEnrichStage(), DemoReportStage()])


def run_once(run_dir: Path, cfg: AppConfig, *, force: bool = False, pipeline: Pipeline | None = None):
    runner = Runner(cfg, run_dir, pipeline or pipe(), RunOptions(force=force))
    runner.prepare("")
    return runner.run()


def test_first_run_executes_everything(tmp_path: Path) -> None:
    cfg = load_config(ROOT / "configs" / "default.yaml")
    res = run_once(tmp_path, cfg)
    assert res.outcomes == {"d00_input": "done", "d10_enrich": "done", "d20_report": "done"}
    assert (tmp_path / "stages" / "d20_report" / "report.md").exists()


def test_second_run_is_fully_cached(tmp_path: Path) -> None:
    cfg = load_config(ROOT / "configs" / "default.yaml")
    run_once(tmp_path, cfg)
    res = run_once(tmp_path, cfg)
    assert res.ran == []
    assert res.skipped == ["d00_input", "d10_enrich", "d20_report"]


def test_artifact_content_is_correct(tmp_path: Path) -> None:
    cfg = load_config(ROOT / "configs" / "default.yaml")
    run_once(tmp_path, cfg)
    report = (tmp_path / "stages" / "d20_report" / "report.md").read_text(encoding="utf-8")
    assert "条目数: 16" in report
    items = json.loads((tmp_path / "stages" / "d10_enrich" / "items_enriched.json").read_text(encoding="utf-8"))
    assert len(items) == 16
    assert all(i["translated_text"].startswith("[en]") for i in items)


def test_config_change_invalidates_downstream(tmp_path: Path) -> None:
    base = load_config(ROOT / "configs" / "default.yaml")
    run_once(tmp_path, base)
    changed = load_config(ROOT / "configs" / "default.yaml", ["qc.readback_frames=3"])
    res = run_once(tmp_path, changed)
    assert res.skipped == []
    assert res.ran == ["d00_input", "d10_enrich", "d20_report"]
    items = json.loads((tmp_path / "stages" / "d00_input" / "items.json").read_text(encoding="utf-8"))
    assert len(items) == 3


def test_unrelated_config_change_keeps_cache(tmp_path: Path) -> None:
    """改 burnin.crf 与 demo 阶段无关，不应触发任何重跑 —— 指纹粒度的关键验证。"""
    base = load_config(ROOT / "configs" / "default.yaml")
    run_once(tmp_path, base)
    unrelated = load_config(ROOT / "configs" / "default.yaml", ["burnin.crf=23"])
    res = run_once(tmp_path, unrelated)
    assert res.ran == []
    assert len(res.skipped) == 3


def test_deleted_artifact_triggers_rerun(tmp_path: Path) -> None:
    cfg = load_config(ROOT / "configs" / "default.yaml")
    run_once(tmp_path, cfg)
    target = tmp_path / "stages" / "d10_enrich" / "items_enriched.json"
    target.unlink()
    res = run_once(tmp_path, cfg)
    assert res.outcomes["d10_enrich"] == "done"
    assert target.exists()


def test_tampered_artifact_triggers_rerun(tmp_path: Path) -> None:
    cfg = load_config(ROOT / "configs" / "default.yaml")
    run_once(tmp_path, cfg)
    target = tmp_path / "stages" / "d10_enrich" / "items_enriched.json"
    target.write_text("[]", encoding="utf-8")  # 尺寸变了
    res = run_once(tmp_path, cfg)
    assert res.outcomes["d10_enrich"] == "done"


def test_force_reruns_everything(tmp_path: Path) -> None:
    cfg = load_config(ROOT / "configs" / "default.yaml")
    run_once(tmp_path, cfg)
    res = run_once(tmp_path, cfg, force=True)
    assert len(res.ran) == 3


def test_stage_version_bump_invalidates_only_that_stage(tmp_path: Path) -> None:
    cfg = load_config(ROOT / "configs" / "default.yaml")
    run_once(tmp_path, cfg)

    p = pipe()
    enrich = p.get("d10_enrich")
    enrich.spec = replace(enrich.spec, version="2")  # type: ignore[misc]
    res = run_once(tmp_path, cfg, pipeline=p)
    assert res.outcomes["d00_input"] == "skipped"
    assert res.outcomes["d10_enrich"] == "done"
    # 上游产物内容可能完全一致，下游按内容哈希判定，允许跳过
    assert res.outcomes["d20_report"] in ("done", "skipped")


def test_only_option_runs_subset(tmp_path: Path) -> None:
    cfg = load_config(ROOT / "configs" / "default.yaml")
    runner = Runner(cfg, tmp_path, pipe(), RunOptions(only={"d00_input"}))
    runner.prepare("")
    res = runner.run()
    assert res.outcomes["d00_input"] == "done"
    assert res.outcomes["d10_enrich"] == "pending"


def test_manifest_roundtrip(tmp_path: Path) -> None:
    cfg = load_config(ROOT / "configs" / "default.yaml")
    run_once(tmp_path, cfg)
    raw = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert raw["schema_version"] == 1
    assert raw["stages"]["d00_input"]["status"] in ("done", "skipped")
    assert raw["stages"]["d00_input"]["artifacts"]["items"]["sha256"]
    assert (tmp_path / "config.used.yaml").exists()


def test_input_identity_recorded_and_changes(tmp_path: Path) -> None:
    """带 -i 的场景：输入身份必须落盘，且文件变化后应触发重跑。"""
    import os

    cfg = load_config(ROOT / "configs" / "default.yaml")
    video = tmp_path / "fake.mp4"
    video.write_bytes(b"x" * 1024)
    run_dir = tmp_path / "run"

    r1 = Runner(cfg, run_dir, pipe(), RunOptions())
    m1 = r1.prepare(str(video))
    r1.run()
    assert m1.input_sha256 and len(m1.input_sha256) == 64
    assert m1.input_size == 1024

    video.write_bytes(b"y" * 2048)
    r2 = Runner(cfg, run_dir, pipe(), RunOptions())
    m2 = r2.prepare(str(video))
    assert m2.input_sha256 != m1.input_sha256
    res = r2.run()
    assert res.outcomes["d00_input"] == "done"

    st = video.stat()
    os.utime(video, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
    r3 = Runner(cfg, run_dir, pipe(), RunOptions())
    m3 = r3.prepare(str(video))
    assert m3.input_sha256 != m2.input_sha256


def test_prepare_missing_input_raises(tmp_path: Path) -> None:
    cfg = load_config(ROOT / "configs" / "default.yaml")
    runner = Runner(cfg, tmp_path / "run", pipe(), RunOptions())
    with pytest.raises(FileNotFoundError):
        runner.prepare(str(tmp_path / "nope.mp4"))
