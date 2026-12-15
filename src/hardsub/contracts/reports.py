"""运行报告 / 清单契约。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from .base import Versioned, HsrModel

StageStatus = Literal["pending", "running", "done", "failed", "skipped", "stale"]


class ArtifactRecord(HsrModel):
    key: str
    rel_path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int = Field(ge=0)


class StageRecord(HsrModel):
    stage_id: str
    stage_version: str
    status: StageStatus = "pending"
    fingerprint: str | None = None
    artifacts: dict[str, ArtifactRecord] = Field(default_factory=dict)
    duration_s: float | None = None
    started_at: str | None = None
    finished_at: str | None = None
    message: str | None = None


class RunManifest(Versioned):
    """runs/<run_id>/manifest.json —— 断点续跑与缓存失效的唯一真相源。"""

    run_id: str
    created_at: str
    input_path: str
    input_sha256: str | None = None
    input_size: int | None = None
    config_hash: str
    config_snapshot: str = "config.used.yaml"
    app_version: str = "0.0.0"
    stages: dict[str, StageRecord] = Field(default_factory=dict)

    def record(self, stage_id: str) -> StageRecord:
        return self.stages.setdefault(stage_id, StageRecord(stage_id=stage_id, stage_version="0"))


class QcIssue(HsrModel):
    level: Literal["info", "warn", "error"] = "warn"
    code: str
    segment_id: str | None = None
    detail: str = ""


class QCReport(Versioned):
    """S120 质检报告。

    与 s120 实际写出的 dict 对齐（v1.2 回放校验时发现模型过严）：
    - ``run_id`` 旧产物未必写，允许缺省；
    - ``metrics`` 是混合类型（如 resolution 是字符串、meta_ok 是布尔），不能限定 float；
    - ``readback`` / ``final`` 是 s120 真实产物的一部分，必须显式声明（extra="forbid"）。
    """

    run_id: str = ""
    issues: list[QcIssue] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    passed: bool = True
    readback: list[dict[str, Any]] = Field(default_factory=list)
    final: str | None = None

    def add(self, code: str, detail: str, level: str = "warn", segment_id: str | None = None) -> None:
        self.issues.append(QcIssue(level=level, code=code, detail=detail, segment_id=segment_id))  # type: ignore[arg-type]
        if level == "error":
            self.passed = False
