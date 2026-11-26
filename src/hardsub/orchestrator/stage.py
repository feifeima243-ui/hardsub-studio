"""Stage 契约与执行上下文。

设计要点：
- Stage 只声明"我要什么配置 / 我产出什么"，不关心缓存、重试、进度。
- 上下文只暴露 ``path()``/``read_upstream()``，禁止 Stage 直接摸 run_dir 之外的路径。
- ``spec.version`` 变了就强制重跑（即使输入没变）——用于修 bug 后精确失效。
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from ..config import AppConfig
from ..contracts.base import canonical_json
from ..contracts.media import VideoMeta
from ..contracts.reports import RunManifest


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


class Stage(ABC):
    spec: ClassVar[StageSpec]

    def config_slice(self, cfg: AppConfig) -> dict[str, Any]:
        """参与指纹的配置子集。默认整份配置——子类应覆盖成最小集合。"""
        return {}

    @abstractmethod
    def run(self, ctx: "StageContext") -> dict[str, Path]:
        """执行并返回 {逻辑名: 文件路径}。"""

    def validate(self, produced: dict[str, Path]) -> None:
        """产物自检。抛异常即视为失败。默认要求文件存在且非空。"""
        for key, p in produced.items():
            if not Path(p).exists():
                raise FileNotFoundError(f"产物缺失: {key} -> {p}")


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
