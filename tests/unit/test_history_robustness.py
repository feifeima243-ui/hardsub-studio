"""第 ① 步：坏数据容错回归测试。

原则：**坏 run 只能降级，不能让 /history 返回 500**。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hardsub.runtime import userconfig
from hardsub.server.app import create_app
from hardsub.server.history import scan_runs, summarize_run


def _manifest(run_dir: Path, *, run_id: str | None = None, created_at: object = "2026-12-01T10:00:00+08:00",
              input_path: object = r"D:\videos\demo.mp4", stages: object = None) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "run_id": run_id or run_dir.name,
        "created_at": created_at,
        "input_path": input_path,
        "app_version": "1.1.0",
        "stages": stages if stages is not None else {},
    }
    (run_dir / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- summarize_run


def test_bad_qc_metric_type_is_ignored(tmp_path: Path) -> None:
    run = tmp_path / "bad_qc"
    _manifest(run)
    _write(run / "stages/s120_qc/qc/qc_report.json",
           json.dumps({"passed": True, "metrics": {"readback_cer_mean": "oops", "n_segments": "x"}}))
    summary = summarize_run(run)
    assert summary.qc is not None
    assert summary.qc.cer is None
    assert summary.qc.n_segments is None


def test_bad_qc_metrics_container_does_not_crash(tmp_path: Path) -> None:
    run = tmp_path / "bad_metrics"
    _manifest(run)
    _write(run / "stages/s120_qc/qc/qc_report.json",
           json.dumps({"passed": True, "metrics": ["not", "a", "dict"], "issues": "nope"}))
    summary = summarize_run(run)
    assert summary.qc is not None
    assert summary.qc.cer is None
    assert summary.qc.issues == 0


def test_bad_usage_types_do_not_crash(tmp_path: Path) -> None:
    run = tmp_path / "bad_usage"
    _manifest(run)
    _write(run / "stages/s70_translate/translate/translate_stats.json",
           json.dumps({"usage": "not-a-dict", "cost": 5}))
    summary = summarize_run(run)
    assert summary.usage_total_tokens is None
    assert summary.cost_usd is None


def test_bad_usage_fields_are_type_checked(tmp_path: Path) -> None:
    run = tmp_path / "bad_usage_fields"
    _manifest(run)
    _write(run / "stages/s70_translate/translate/translate_stats.json",
           json.dumps({"usage": {"total_tokens": "100", "prompt_tokens": True},
                       "cost": {"usd": "1.0", "known": "yes", "model": 123}}))
    summary = summarize_run(run)
    assert summary.usage_total_tokens is None   # "100" 不做隐式转换
    assert summary.usage_prompt_tokens is None  # bool 不算数字
    assert summary.cost_usd is None
    assert summary.cost_model is None


def test_bad_manifest_field_types_do_not_crash(tmp_path: Path) -> None:
    run = tmp_path / "bad_manifest_fields"
    _manifest(run, created_at=12345, input_path={"a": 1}, stages="not-a-dict")
    summary = summarize_run(run)
    assert summary.status == "incomplete"
    assert summary.degraded is True
    assert summary.input_name == run.name


def test_broken_manifest_marks_degraded(tmp_path: Path) -> None:
    run = tmp_path / "broken_manifest"
    run.mkdir()
    _write(run / "manifest.json", "{broken json")
    summary = summarize_run(run)
    assert summary.status == "incomplete"
    assert summary.degraded is True
    assert "manifest" in (summary.degraded_reason or "")


# --------------------------------------------------------------------------- scan_runs


def test_scan_survives_a_mix_of_bad_runs(tmp_path: Path) -> None:
    good = tmp_path / "good"
    _manifest(good, stages={"s00_probe": {"status": "done", "duration_s": 1.0}})
    bad_qc = tmp_path / "bad_qc"
    _manifest(bad_qc)
    _write(bad_qc / "stages/s120_qc/qc/qc_report.json", json.dumps({"passed": True, "metrics": {"readback_cer_mean": "oops"}}))
    bad_usage = tmp_path / "bad_usage"
    _manifest(bad_usage)
    _write(bad_usage / "stages/s70_translate/translate/translate_stats.json", json.dumps({"usage": "xx"}))
    broken = tmp_path / "broken"
    broken.mkdir()
    _write(broken / "manifest.json", "{broken")

    runs = scan_runs(tmp_path)
    ids = {r.run_id for r in runs}
    assert {"good", "bad_qc", "bad_usage", "broken"} <= ids
    assert next(r for r in runs if r.run_id == "good").status == "incomplete"


def test_scan_degrades_when_summarize_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = tmp_path / "boom"
    _manifest(run)
    import hardsub.server.history as history

    def _explode(_path):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(history, "summarize_run", _explode)
    runs = scan_runs(tmp_path)
    assert len(runs) == 1
    assert runs[0].degraded is True
    assert "kaboom" in (runs[0].degraded_reason or "")


def test_scan_skips_non_directories(tmp_path: Path) -> None:
    (tmp_path / "afile.txt").write_text("hi", encoding="utf-8")
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "manifest.json").write_text("{}", encoding="utf-8")
    assert scan_runs(tmp_path) == []


# --------------------------------------------------------------------------- HTTP 层


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    app = create_app(runs_root=tmp_path, probe=False)
    return TestClient(app)


def _run_with_manifest(runs_root: Path, name: str) -> Path:
    run = runs_root / name
    _manifest(run)
    return run


def test_history_endpoint_survives_bad_runs(client: TestClient, tmp_path: Path) -> None:
    good = _run_with_manifest(tmp_path, "good")
    _write(good / "stages/s120_qc/qc/qc_report.json",
           json.dumps({"passed": True, "metrics": {"readback_cer_mean": 0.05, "residual_rate": 0.0, "n_segments": 3}}))
    bad = _run_with_manifest(tmp_path, "bad")
    _write(bad / "stages/s120_qc/qc/qc_report.json",
           json.dumps({"passed": True, "metrics": {"readback_cer_mean": "oops"}}))
    broken = tmp_path / "broken"
    broken.mkdir()
    _write(broken / "manifest.json", "{broken")

    resp = client.get("/history")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    ids = {r["run_id"] for r in body["runs"]}
    assert {"good", "bad", "broken"} <= ids
    bad_row = next(r for r in body["runs"] if r["run_id"] == "bad")
    assert bad_row["qc"]["cer"] is None


def test_subtitles_endpoint_returns_409_on_corrupt_file(client: TestClient, tmp_path: Path) -> None:
    run = _run_with_manifest(tmp_path, "corrupt")
    _write(run / "stages/s70_translate/segments/segments_tgt.json", "{not json")
    resp = client.get("/runs/corrupt/subtitles")
    assert resp.status_code == 409
    assert "损坏" in resp.json()["detail"]


def test_stats_endpoint_returns_409_on_corrupt_file(client: TestClient, tmp_path: Path) -> None:
    run = _run_with_manifest(tmp_path, "corrupt")
    _write(run / "stages/s70_translate/translate/translate_stats.json", "{not json")
    resp = client.get("/runs/corrupt/stats")
    assert resp.status_code == 409


def test_stats_endpoint_returns_409_on_non_object(client: TestClient, tmp_path: Path) -> None:
    run = _run_with_manifest(tmp_path, "liststats")
    _write(run / "stages/s70_translate/translate/translate_stats.json", "[1, 2, 3]")
    resp = client.get("/runs/liststats/stats")
    assert resp.status_code == 409


# --------------------------------------------------------------------------- 配置读取


def _settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: object) -> Path:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    monkeypatch.delenv("HSR_DATA_HOME", raising=False)
    path = tmp_path / "LocalAppData" / "hardsub-studio" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_translate_section_wrong_type_falls_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _settings(monkeypatch, tmp_path, {"translate": "oops"})
    cfg = userconfig.get_translate()
    assert cfg["engine"] == "ollama"
    assert cfg["has_key"] is False
    assert cfg["api_base"].startswith("https://")


def test_translate_fields_wrong_type_fall_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _settings(monkeypatch, tmp_path, {"translate": {"engine": 123, "api_base": 42, "model": ["x"], "api_key_enc": 5}})
    cfg = userconfig.get_translate()
    assert cfg["engine"] == "ollama"
    assert cfg["api_base"].startswith("https://")
    assert cfg["model"]
    assert cfg["has_key"] is False


def test_settings_json_top_level_not_object(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _settings(monkeypatch, tmp_path, ["not", "an", "object"])
    cfg = userconfig.get_translate()
    assert cfg["engine"] == "ollama"


def test_data_dir_non_string_is_ignored(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from hardsub.runtime import appdirs

    _settings(monkeypatch, tmp_path, {"data_dir": {"bad": "type"}})
    assert appdirs._saved_data_dir() == ""
