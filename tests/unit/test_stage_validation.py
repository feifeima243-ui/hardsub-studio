"""第 ③ 步：阶段产物契约校验测试（全部用 tmp_path 构造，不依赖真实 runs/）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hardsub.config import load_config
from hardsub.errors import HsrError
from hardsub.contracts.media import VideoMeta
from hardsub.contracts.reports import QCReport
from hardsub.orchestrator import Pipeline, RunOptions, Runner
from hardsub.orchestrator.stage import (
    ArtifactContractError,
    Stage,
    StageContext,
    StageSpec,
    validate_artifact,
)
from hardsub.server.app import create_app
from hardsub.server.history import summarize_run

ROOT = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------- helpers


def _meta(**overrides) -> dict:
    payload = {
        "schema_version": 1,
        "path": "v.mp4",
        "duration_s": 1.0,
        "size_bytes": 1024,
        "video": {"width": 720, "height": 1280, "fps": 30.0},
        "display_width": 720,
        "display_height": 1280,
        "fps": 30.0,
        "has_audio": False,
    }
    payload.update(overrides)
    return payload


def _write(path: Path, obj) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return path


def _valid_spec(**kwargs) -> StageSpec:
    return StageSpec(id="s99_test", title="测试阶段", produces=("meta",), **kwargs)


class _StaticStage(Stage):
    """返回预置产物的测试 stage。"""

    def __init__(self, produced: dict[str, Path], spec: StageSpec | None = None) -> None:
        self._produced = produced
        self.spec = spec or _valid_spec()
        self._produced_raw = produced  # 保留别名，防止 linter 误报

    def run(self, ctx: StageContext) -> dict[str, Path]:
        return self._produced


# --------------------------------------------------------------------------- 三层校验


def test_valid_artifact_passes(tmp_path: Path) -> None:
    path = _write(tmp_path / "meta.json", _meta())
    assert validate_artifact(path, VideoMeta, stage_id="s00_probe", artifact="meta") == []


def test_missing_file_raises_with_layer_and_names(tmp_path: Path) -> None:
    path = tmp_path / "meta.json"
    with pytest.raises(ArtifactContractError) as excinfo:
        validate_artifact(path, VideoMeta, stage_id="s00_probe", artifact="meta")
    message = str(excinfo.value)
    assert "s00_probe" in message and "meta" in message
    assert "[存在性]" in message


def test_bad_json_raises_with_artifact_name(tmp_path: Path) -> None:
    path = _write(tmp_path / "meta.json", "{not json")
    with pytest.raises(ArtifactContractError) as excinfo:
        validate_artifact(path, VideoMeta, stage_id="s00_probe", artifact="meta")
    message = str(excinfo.value)
    assert "s00_probe" in message and "meta" in message
    assert "[JSON解析]" in message


def test_non_object_json_fails_cleanly(tmp_path: Path) -> None:
    path = _write(tmp_path / "meta.json", "[1, 2, 3]")
    with pytest.raises(ArtifactContractError) as excinfo:
        validate_artifact(path, VideoMeta, stage_id="s00_probe", artifact="meta")
    assert "JSON" in str(excinfo.value)


def test_field_type_error_reports_field_path(tmp_path: Path) -> None:
    bad = _meta()
    bad["video"]["width"] = "not-a-number"
    path = _write(tmp_path / "meta.json", bad)
    with pytest.raises(ArtifactContractError) as excinfo:
        validate_artifact(path, VideoMeta, stage_id="s00_probe", artifact="meta")
    message = str(excinfo.value)
    assert "[契约模型]" in message
    assert "meta" in message
    assert "video.width" in message, f"报错应包含字段路径，实际: {message}"


def test_stage_validate_uses_validators(tmp_path: Path) -> None:
    good = _write(tmp_path / "good.json", _meta())
    stage = _StaticStage({"meta": good}, spec=_valid_spec(validators=(("meta", VideoMeta),)))
    stage.validate({"meta": good})  # 不抛

    bad = _write(tmp_path / "bad.json", _meta(size_bytes=-1))
    stage2 = _StaticStage({"meta": bad}, spec=_valid_spec(validators=(("meta", VideoMeta),)))
    with pytest.raises(ArtifactContractError):
        stage2.validate({"meta": bad})


def test_unregistered_stage_only_checks_existence(tmp_path: Path) -> None:
    """未登记 validators 的阶段保持原行为：只看文件存在，不做 JSON/模型校验。"""
    junk = _write(tmp_path / "whatever.json", "{this is not json")
    stage = _StaticStage({"meta": junk}, spec=_valid_spec())
    stage.validate({"meta": junk})  # 不抛

    missing = tmp_path / "missing.json"
    with pytest.raises(ArtifactContractError):
        stage.validate({"meta": missing})


# --------------------------------------------------------------------------- schema_version


def test_old_schema_version_strict_raises(tmp_path: Path) -> None:
    path = _write(tmp_path / "meta.json", _meta(schema_version=0))
    with pytest.raises(ArtifactContractError) as excinfo:
        validate_artifact(path, VideoMeta, stage_id="s00_probe", artifact="meta")
    message = str(excinfo.value)
    assert "[版本]" in message
    assert "schema_version=0" in message


def test_old_schema_version_non_strict_warns_and_skips(tmp_path: Path) -> None:
    # 即便字段也不合法，非严格模式只提示"旧版本产物，跳过严格校验"，不抛不按新 schema 猜
    payload = _meta(schema_version=0)
    payload["video"]["width"] = "bad"
    path = _write(tmp_path / "meta.json", payload)
    warnings = validate_artifact(path, VideoMeta, stage_id="s00_probe", artifact="meta", strict=False)
    assert len(warnings) == 1
    assert "旧版本产物" in warnings[0]
    assert "跳过严格校验" in warnings[0]


def test_missing_schema_version_is_compat_for_qc_report(tmp_path: Path) -> None:
    """s120 旧报告没有 schema_version：按当前契约兼容校验（不报错、不按版本拒绝）。"""
    path = _write(tmp_path / "qc_report.json", {
        "passed": True,
        "issues": [],
        "metrics": {"resolution": "720x1280", "meta_ok": True, "readback_cer_mean": 0.05},
        "readback": [{"segment": "s0001", "cer": 0.0, "expect": "x", "got": "x"}],
        "final": "D:/x/final.mp4",
    })
    assert validate_artifact(path, QCReport, stage_id="s120_qc", artifact="report_json") == []


# --------------------------------------------------------------------------- 场景区分


def test_non_strict_never_raises_on_bad_artifacts(tmp_path: Path) -> None:
    missing = validate_artifact(tmp_path / "nope.json", VideoMeta, stage_id="s00_probe", artifact="meta", strict=False)
    assert missing and "存在性" in missing[0]

    bad_json = _write(tmp_path / "bad.json", "{broken")
    issues = validate_artifact(bad_json, VideoMeta, stage_id="s00_probe", artifact="meta", strict=False)
    assert issues and "JSON解析" in issues[0]

    bad_field = _write(tmp_path / "bad_field.json", _meta(fps=0))
    issues2 = validate_artifact(bad_field, VideoMeta, stage_id="s00_probe", artifact="meta", strict=False)
    assert issues2 and "契约模型" in issues2[0]


def test_history_read_path_degrades_not_raises(tmp_path: Path) -> None:
    """历史读取：qc 契约校验失败只标 degraded，不炸。"""
    run = tmp_path / "run_bad"
    run.mkdir()
    (run / "manifest.json").write_text(json.dumps({"run_id": "run_bad", "stages": {}}), encoding="utf-8")
    _write(run / "stages/s120_qc/qc/qc_report.json", {"passed": True, "metrics": "not-a-dict"})
    summary = summarize_run(run)  # 不抛
    assert summary.degraded is True
    assert "契约校验失败" in (summary.degraded_reason or "")


def test_stage_json_contract_fail_fast_in_runner(tmp_path: Path) -> None:
    """阶段执行后校验失败 → 阻断（Runner 抛 StageError），不会把坏产物当成功。"""
    cfg = load_config(ROOT / "configs" / "default.yaml")

    class _BadMetaStage(Stage):
        spec = StageSpec(
            id="e00_bad", title="坏产物测试", deps=(),
            produces=("meta",), validators=(("meta", VideoMeta),),
        )

        def run(self, ctx: StageContext) -> dict[str, Path]:
            path = ctx.path("meta.json")
            path.write_text(json.dumps(_meta(video={"width": "oops", "height": 10, "fps": 1.0})), encoding="utf-8")
            return {"meta": path}

    runner = Runner(cfg, tmp_path / "run", Pipeline([_BadMetaStage()]), RunOptions())
    runner.prepare("")
    with pytest.raises(HsrError) as excinfo:
        runner.run()
    assert "e00_bad" in str(excinfo.value)
    assert "契约校验失败" in str(excinfo.value)


def test_first_batch_validators_registered() -> None:
    from hardsub.stages.align import AlignStage
    from hardsub.stages.probe import ProbeStage
    from hardsub.stages.qc import QcStage
    from hardsub.stages.segment import SegmentStage
    from hardsub.stages.translate import TranslateStage
    from hardsub.contracts.subtitles import Subtitles

    assert dict(ProbeStage.spec.validators) == {"meta": VideoMeta}
    assert dict(SegmentStage.spec.validators) == {"segments": Subtitles}
    assert dict(AlignStage.spec.validators) == {"segments_final": Subtitles}
    assert dict(TranslateStage.spec.validators) == {"segments_tgt": Subtitles}
    assert dict(QcStage.spec.validators) == {"report_json": QCReport}


def test_subtitles_endpoint_adds_warnings_on_contract_failure(tmp_path: Path) -> None:
    run = tmp_path / "r1"
    _write(run / "manifest.json", {"run_id": "r1", "stages": {}})
    _write(run / "stages/s70_translate/segments/segments_tgt.json", {
        "schema_version": 1,
        "video": {"path": "v", "duration_s": 1.0, "size_bytes": 1,
                  "video": {"width": 720, "height": 1280, "fps": 30.0},
                  "display_width": 720, "display_height": 1280, "fps": 30.0},
        "segments": [{"segment_id": "bad-id"}],   # 模型不合法
    })
    app = create_app(runs_root=tmp_path, probe=False)
    resp = TestClient(app).get("/runs/r1/subtitles")
    assert resp.status_code == 200
    body = resp.json()
    assert body["warnings"], "契约校验失败应给出降级告警"
    assert "契约校验失败" in body["warnings"][0]
