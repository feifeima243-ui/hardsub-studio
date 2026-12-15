"""Stage 契约与执行上下文。

设计要点：
- Stage 只声明"我要什么配置 / 我产出什么"，不关心缓存、重试、进度。
- 上下文只暴露 ``path()``/``read_upstream()``，禁止 Stage 直接摸 run_dir 之外的路径。
- ``spec.version`` 变了就强制重跑（即使输入没变）——用于修 bug 后精确失效。

产物契约校验（v1.2）：
- ``StageSpec.validators`` 声明 {逻辑产物名: pydantic 模型}；
- 默认 ``validate()`` 三层：**存在 → 可解析 JSON → 过契约模型**，失败即抛
  ``ArtifactContractError``（阶段 fail fast，runner 会把它包成 StageError）；
- 历史读取路径（/history、字幕编辑器等）调用 ``validate_artifact(..., strict=False)``：
  返回告警列表、**绝不抛异常**，只做降级提示；
- schema_version 与当前不一致：严格模式直接失败（无迁移路径，请 --force 重跑）；
  非严格模式返回"旧版本产物，跳过严格校验"告警，不按新 schema 猜着解析。
"""

from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ValidationError

from ..config import AppConfig
from ..contracts.base import SCHEMA_VERSION, Versioned
from ..contracts.media import VideoMeta
from ..contracts.reports import RunManifest
from ..errors import HsrError

logger = logging.getLogger(__name__)

_WARNED: set[str] = set()


class ArtifactContractError(HsrError):
    """阶段产物不符合契约。附阶段名/产物名/失败层，便于定位。"""

    exit_code = 8


def _warn_once(key: str, message: str, *args: Any) -> None:
    if key in _WARNED:
        return
    _WARNED.add(key)
    logger.warning(message, *args)


def _format_validation_error(exc: ValidationError, *, limit: int = 8) -> str:
    """把 pydantic 错误格式化成"字段路径: 原因"，不打整段堆栈。"""
    parts: list[str] = []
    errors = exc.errors()
    for err in errors[:limit]:
        loc = ".".join(str(x) for x in err.get("loc", ())) or "<root>"
        parts.append(f"{loc}: {err.get('msg')}")
    if len(errors) > limit:
        parts.append(f"...(+{len(errors) - limit} more)")
    return "; ".join(parts)


def validate_artifact(
    path: str | Path,
    model_cls: type[BaseModel],
    *,
    stage_id: str,
    artifact: str,
    strict: bool = True,
) -> list[str]:
    """校验单个 JSON 产物。

    - ``strict=True``：任何失败抛 ``ArtifactContractError``（新产物硬门槛）；
    - ``strict=False``：返回告警列表、绝不抛异常（历史产物降级提示）。

    三层检查：存在 → 可解析 JSON → 过契约模型。
    错误信息统一包含：阶段名、产物名、文件名、失败层、具体原因。
    """
    issues: list[str] = []

    def fail(layer: str, detail: str, *, fatality: str = "") -> None:
        message = (
            f"阶段 {stage_id} 的产物 {artifact}（{Path(path).name}）"
            f"契约校验失败[{layer}]：{detail}"
        )
        if strict:
            raise ArtifactContractError(message)
        issues.append(message + (f"；{fatality}" if fatality else ""))

    p = Path(path)
    if not p.exists():
        fail("存在性", f"文件不存在: {p}")
        return issues
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        fail("存在性", f"无法读取: {type(exc).__name__}: {exc}")
        return issues
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as exc:
        fail("JSON解析", f"{type(exc).__name__}: {exc}")
        return issues
    if not isinstance(data, dict):
        fail("JSON结构", "顶层不是 JSON object")
        return issues

    # 版本守卫：只处理"存在且不一致"的情况；缺少 schema_version 的旧产物按兼容处理
    version = data.get("schema_version")
    if version is not None and version != SCHEMA_VERSION:
        detail = (
            f"schema_version={version}，当前程序需要 {SCHEMA_VERSION}；"
            "该版本没有迁移路径，请用 --force 重跑该阶段"
        )
        if issubclass(model_cls, Versioned):
            if strict:
                raise ArtifactContractError(
                    f"阶段 {stage_id} 的产物 {artifact}（{p.name}）契约校验失败[版本]：{detail}"
                )
            issues.append(
                f"阶段 {stage_id} 的产物 {artifact}（{p.name}）[版本]："
                f"旧版本产物（schema_version={version}，当前={SCHEMA_VERSION}），跳过严格校验"
            )
            return issues

    if version is None and issubclass(model_cls, Versioned):
        _warn_once(
            f"no-version:{stage_id}:{artifact}",
            "产物 %s.%s 缺少 schema_version（旧格式/未版本化产物），按当前契约兼容校验",
            stage_id, artifact,
        )

    try:
        model_cls.model_validate(data)
    except ValidationError as exc:
        fail("契约模型", _format_validation_error(exc))
    except Exception as exc:  # noqa: BLE001 - 未知异常也要明确报告
        fail("契约模型", f"{type(exc).__name__}: {exc}")
    return issues


@dataclass(frozen=True)
class StageSpec:
    id: str
    title: str
    deps: tuple[str, ...] = ()
    version: str = "1"
    heavy: bool = False
    """是否会加载模型/占用显存——ResourceBroker 与 doctor 用。"""
    produces: tuple[str, ...] = ()
    """逻辑产物名，仅用于文档/UI 展示。"""
    validators: tuple[tuple[str, type[BaseModel]], ...] = ()
    """{逻辑产物名: pydantic 模型}；未声明的产物只做"存在"检查。"""


class Stage(ABC):
    spec: ClassVar[StageSpec]

    def config_slice(self, cfg: AppConfig) -> dict[str, Any]:
        """参与指纹的配置子集。默认整份配置——子类应覆盖成最小集合。"""
        return {}

    @abstractmethod
    def run(self, ctx: "StageContext") -> dict[str, Path]:
        """执行并返回 {逻辑名: 文件路径}。"""

    def validate(self, produced: dict[str, Path]) -> None:
        """产物自检。抛异常即视为失败。

        默认要求：
        1. 每个产物存在；
        2. 声明了 validators 的产物：可解析 JSON + 通过契约模型；
        3. 未声明 validators 的产物：保持原有行为，只查存在。
        """
        for key, p in produced.items():
            if not Path(p).exists():
                raise ArtifactContractError(
                    f"阶段 {self.spec.id} 的产物 {key}（{Path(p).name}）契约校验失败[存在性]："
                    f"文件不存在: {p}"
                )

        declared = dict(getattr(self.spec, "validators", ()) or ())
        missing = [key for key in declared if key not in produced]
        if missing:
            raise ArtifactContractError(
                f"阶段 {self.spec.id} 声明了产物校验器但未产出：{', '.join(missing)}"
            )

        for key, model_cls in declared.items():
            validate_artifact(
                produced[key], model_cls,
                stage_id=self.spec.id, artifact=key, strict=True,
            )


@dataclass
class StageContext:
    cfg: AppConfig
    run_dir: Path
    stage: Stage
    manifest: RunManifest
    upstream: dict[str, dict[str, Path]] = field(default_factory=dict)
    log_fn: Any = None

    @property
    def dir(self) -> Path:
        d = self.run_dir / "stages" / self.stage.spec.id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def path(self, name: str) -> Path:
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def log(self, message: str) -> None:
        if self.log_fn:
            self.log_fn(message)

    def fingerprint_payload(self) -> dict[str, Any]:
        ups: dict[str, dict[str, str]] = {}
        for dep, arts in self.upstream.items():
            ups[dep] = {k: v.name for k, v in sorted(arts.items())}
        return {
            "stage_id": self.stage.spec.id,
            "stage_version": self.stage.spec.version,
            "config": self.stage.config_slice(self.cfg),
            "upstream": ups,
        }

    def write_json(self, name: str, obj: Any) -> Path:
        p = self.path(name)
        if hasattr(obj, "model_dump_json"):
            text = obj.model_dump_json(indent=2)
        else:
            text = json.dumps(obj, ensure_ascii=False, indent=2)
        p.write_text(text, encoding="utf-8")
        return p

    def read_upstream_json(self, stage_id: str, key: str) -> Any:
        try:
            p = self.upstream[stage_id][key]
        except KeyError as exc:
            raise KeyError(f"上游产物不存在: {stage_id}.{key}") from exc
        return json.loads(Path(p).read_text(encoding="utf-8"))

    def video_meta(self) -> VideoMeta | None:
        """复用 s00_probe 的结果，避免重复 ffprobe。

        不看 upstream（下游阶段不一定显式依赖 probe），直接读 manifest 里登记的产物，
        这样 s20/s30/s40 的 deps 不必为了拿元数据而虚增。
        """
        rec = self.manifest.stages.get("s00_probe")
        if rec is not None and "meta" in rec.artifacts:
            p = self.run_dir / rec.artifacts["meta"].rel_path
            if p.exists():
                return VideoMeta.model_validate_json(p.read_text(encoding="utf-8"))
        try:
            return VideoMeta.model_validate(self.read_upstream_json("s00_probe", "meta"))
        except (KeyError, ValueError):
            return None
