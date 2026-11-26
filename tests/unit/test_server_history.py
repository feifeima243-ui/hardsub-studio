"""P1.1：/history 扫描与 /health 的测试（不碰网络、不碰子进程）。"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hardsub.server.app import create_app
from hardsub.server.history import scan_runs, summarize_run

STAGES_DONE = 13


def _write_manifest(
    run_dir: Path,
    *,
    run_id: str | None = None,
    created_at: str = "2026-11-25T21:50:00+08:00",
    input_path: str = r"D:\videos\demo.mp4",
    n_done: int = STAGES_DONE,
    failed: bool = False,
    durations: dict[str, float] | None = None,
) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    stages: dict[str, dict] = {}
    for i in range(n_done):
        sid = f"s{i:02d}_x"
        stages[sid] = {"stage_id": sid, "status": "done", "duration_s": (durations or {}).get(sid, 1.0)}
    if failed:
        stages["s99_boom"] = {"stage_id": "s99_boom", "status": "failed", "duration_s": 0.5}
    manifest = {
        "schema_version": 1,
        "run_id": run_id or run_dir.name,
        "created_at": created_at,
        "input_path": input_path,
        "app_version": "0.1.0-alpha",
        "stages": stages,
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def _write_qc(run_dir: Path, *, passed: bool = True, cer: float = 0.056, residual: float = 0.21) -> None:
    qc_dir = run_dir / "stages" / "s120_qc" / "qc"
    qc_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "passed": passed,
        "issues": [] if passed else [{"code": "residual_text", "detail": "4/19"}],
        "metrics": {
            "readback_cer_mean": cer,
            "residual_rate": residual,
            "n_segments": 19,
        },
        "readback": [],
    }
    (qc_dir / "qc_report.json").write_text(json.dumps(payload), encoding="utf-8")


# --------------------------------------------------------------------------- 解析


def test_summarize_done_run(tmp_path: Path) -> None:
    run = tmp_path / "run_a"
    _write_manifest(run)
    _write_qc(run)
    final = run / "stages" / "s110_burnin" / "output" / "final.mp4"
    final.parent.mkdir(parents=True, exist_ok=True)
    final.write_bytes(b"x")

    s = summarize_run(run)
    assert s.status == "done"
    assert s.run_id == "run_a"
    assert s.input_name == "demo.mp4"
    assert s.stages_done == STAGES_DONE
    assert s.elapsed_s == pytest.approx(13.0)
    assert s.qc is not None and s.qc.passed is True
    assert s.qc.cer == pytest.approx(0.056)
    assert s.artifacts["final_video"].endswith("final.mp4")
    assert "qc_json" in s.artifacts


def test_summarize_failed_run(tmp_path: Path) -> None:
    run = tmp_path / "run_fail"
    _write_manifest(run, n_done=5, failed=True)
    assert summarize_run(run).status == "failed"


def test_summarize_incomplete_without_manifest(tmp_path: Path) -> None:
    run = tmp_path / "run_empty"
    run.mkdir()
    s = summarize_run(run)
    assert s.status == "incomplete"
    assert s.stages_done == 0
    assert s.elapsed_s is None
    assert s.qc is None
    assert s.artifacts == {}


def test_broken_manifest_does_not_raise(tmp_path: Path) -> None:
    run = tmp_path / "run_broken"
    run.mkdir()
    (run / "manifest.json").write_text("{not json", encoding="utf-8")
    s = summarize_run(run)
    assert s.status == "incomplete"
    assert s.input_name == "run_broken"


def test_broken_qc_is_ignored(tmp_path: Path) -> None:
    run = tmp_path / "run_qc_broken"
    _write_manifest(run)
    qc = run / "stages" / "s120_qc" / "qc" / "qc_report.json"
    qc.parent.mkdir(parents=True, exist_ok=True)
    qc.write_text("]]", encoding="utf-8")
    s = summarize_run(run)
    assert s.qc is None
    assert s.status == "done"


# --------------------------------------------------------------------------- 扫描


def test_scan_ignores_dirs_without_manifest(tmp_path: Path) -> None:
    (tmp_path / "no_manifest").mkdir()
    _write_manifest(tmp_path / "good")
    runs = scan_runs(tmp_path)
    assert [r.run_id for r in runs] == ["good"]


def test_scan_sorted_by_created_at_desc(tmp_path: Path) -> None:
    _write_manifest(tmp_path / "old", created_at="2026-11-20T10:00:00+08:00")
    _write_manifest(tmp_path / "new", created_at="2026-11-25T10:00:00+08:00")
    _write_manifest(tmp_path / "mid", created_at="2026-11-23T10:00:00+08:00")
    assert [r.run_id for r in scan_runs(tmp_path)] == ["new", "mid", "old"]


def test_scan_limit(tmp_path: Path) -> None:
    for i in range(5):
        _write_manifest(tmp_path / f"r{i}", created_at=f"2026-11-2{i}T10:00:00+08:00")
    assert len(scan_runs(tmp_path, limit=2)) == 2


def test_scan_missing_root_returns_empty(tmp_path: Path) -> None:
    assert scan_runs(tmp_path / "nope") == []


def test_scan_skips_hidden_dirs(tmp_path: Path) -> None:
    _write_manifest(tmp_path / ".cache")
    _write_manifest(tmp_path / "visible")
    assert [r.run_id for r in scan_runs(tmp_path)] == ["visible"]


def test_skipped_counts_as_complete(tmp_path: Path) -> None:
    """缓存命中的阶段写的是 skipped，必须算"已完成"——真实 runs/m3_a 就是这种形态。"""
    run = tmp_path / "run_cached"
    run.mkdir()
    stages = {f"s{i:02d}_x": {"status": "skipped", "duration_s": 1.0} for i in range(STAGES_DONE)}
    (run / "manifest.json").write_text(
        json.dumps({"run_id": "run_cached", "input_path": r"D:\v\a.mp4", "stages": stages}), encoding="utf-8"
    )
    s = summarize_run(run)
    assert s.status == "done"
    assert s.stages_done == STAGES_DONE


def test_mixed_done_and_skipped(tmp_path: Path) -> None:
    run = tmp_path / "run_mix"
    run.mkdir()
    stages = {f"s{i:02d}_x": {"status": "done" if i % 2 else "skipped"} for i in range(STAGES_DONE)}
    (run / "manifest.json").write_text(json.dumps({"run_id": "run_mix", "stages": stages}), encoding="utf-8")
    assert summarize_run(run).status == "done"


def test_running_status(tmp_path: Path) -> None:
    run = tmp_path / "run_run"
    run.mkdir()
    stages = {"s00_probe": {"status": "done"}, "s10_extract": {"status": "running"}}
    (run / "manifest.json").write_text(json.dumps({"run_id": "run_run", "stages": stages}), encoding="utf-8")
    s = summarize_run(run)
    assert s.status == "running"
    assert s.stages_done == 1


def test_stale_running_is_reported_as_incomplete(tmp_path: Path) -> None:
    """进程被 kill 后 manifest 残留 running，超过阈值应显示为未完成而不是"进行中"。"""
    import os

    run = tmp_path / "run_stale"
    run.mkdir()
    stages = {"s00_probe": {"status": "done"}, "s10_extract": {"status": "running"}}
    manifest = run / "manifest.json"
    manifest.write_text(json.dumps({"run_id": "run_stale", "stages": stages}), encoding="utf-8")
    old = time.time() - 3600
    os.utime(manifest, (old, old))

    assert summarize_run(run).status == "incomplete"


def test_recent_running_stays_running(tmp_path: Path) -> None:
    run = tmp_path / "run_fresh"
    run.mkdir()
    (run / "manifest.json").write_text(
        json.dumps({"run_id": "run_fresh", "stages": {"s10_extract": {"status": "running"}}}),
        encoding="utf-8",
    )
    assert summarize_run(run).status == "running"


def test_failed_beats_running(tmp_path: Path) -> None:
    run = tmp_path / "run_fr"
    run.mkdir()
    stages = {"s00_probe": {"status": "failed"}, "s10_extract": {"status": "running"}}
    (run / "manifest.json").write_text(json.dumps({"run_id": "run_fr", "stages": stages}), encoding="utf-8")
    assert summarize_run(run).status == "failed"


# --------------------------------------------------------------------------- HTTP


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    _write_manifest(tmp_path / "run_a")
    _write_qc(tmp_path / "run_a")
    app = create_app(runs_root=tmp_path, probe=False)
    return TestClient(app)


def test_health(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["version"]
    assert body["ffmpeg_ok"] is True
    assert body["ollama_ok"] is False  # probe=False 时不探测
    assert body["gpu"] is False


def test_history_ok(client: TestClient) -> None:
    r = client.get("/history")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    run = body["runs"][0]
    assert run["run_id"] == "run_a"
    assert run["status"] == "done"
    assert run["qc"]["passed"] is True
    assert body["runs_root"].endswith("run_a") is False  # 是根目录


def test_history_limit_query(client: TestClient) -> None:
    assert client.get("/history", params={"limit": 1}).status_code == 200
    assert client.get("/history", params={"limit": 0}).status_code == 422
    assert client.get("/history", params={"limit": 9999}).status_code == 422


def test_history_empty_root(tmp_path: Path) -> None:
    empty = tmp_path / "empty_runs"
    empty.mkdir()
    c = TestClient(create_app(runs_root=empty, probe=False))
    body = c.get("/history").json()
    assert body["runs"] == []
    assert body["total"] == 0
