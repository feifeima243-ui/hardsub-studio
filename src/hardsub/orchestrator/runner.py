"""执行器：拓扑排序 + 内容哈希缓存 + 断点续跑。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import AppConfig, config_hash, dump_used
from ..contracts.base import canonical_json
from ..contracts.reports import ArtifactRecord, RunManifest, StageRecord
from ..errors import CacheError, StageError
from . import manifest as manifest_io
from .artifact import fast_unchanged, record, sha256_bytes, strict_unchanged
from .stage import Stage, StageContext


class Pipeline:
    """一组 Stage 的静态图。构造时校验：id 唯一、依赖存在、无环。"""

    def __init__(self, stages: list[Stage] | None = None) -> None:
        self._stages: dict[str, Stage] = {}
        for st in stages or []:
            self.add(st)

    def add(self, stage: Stage) -> None:
        sid = stage.spec.id
        if sid in self._stages:
            raise ValueError(f"重复的 stage id: {sid}")
        self._stages[sid] = stage

    def __contains__(self, sid: object) -> bool:
        return sid in self._stages

    def get(self, sid: str) -> Stage:
        try:
            return self._stages[sid]
        except KeyError as exc:
            raise KeyError(f"未注册的 stage: {sid}") from exc

    @property
    def ids(self) -> list[str]:
        return list(self._stages)

    def ordered(self) -> list[Stage]:
        return [self._stages[i] for i in self._toposort()]

    def _toposort(self) -> list[str]:
        indeg: dict[str, int] = {}
        for sid, st in self._stages.items():
            for dep in st.spec.deps:
                if dep not in self._stages:
                    raise ValueError(f"stage {sid} 依赖未注册的 stage: {dep}")
            indeg[sid] = len(st.spec.deps)
        ready = sorted([s for s, d in indeg.items() if d == 0])
        out: list[str] = []
        while ready:
            sid = ready.pop(0)
            out.append(sid)
            for other, st in self._stages.items():
                if sid in st.spec.deps:
                    indeg[other] -= 1
                    if indeg[other] == 0:
                        ready.append(other)
            ready.sort()
        if len(out) != len(self._stages):
            raise ValueError(f"stage 依赖存在环: 已完成 {out}，未完成 {set(self._stages) - set(out)}")
        return out


@dataclass
class RunOptions:
    force: bool = False
    verify: bool = False
    only: set[str] | None = None
    stop_after: str | None = None
    dry_run: bool = False


@dataclass
class RunResult:
    manifest: RunManifest
    outcomes: dict[str, str] = field(default_factory=dict)  # stage_id -> done|skipped|failed|pending
    elapsed_s: float = 0.0

    @property
    def ran(self) -> list[str]:
        return [k for k, v in self.outcomes.items() if v == "done"]

    @property
    def skipped(self) -> list[str]:
        return [k for k, v in self.outcomes.items() if v == "skipped"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Runner:
    def __init__(
        self,
        cfg: AppConfig,
        run_dir: Path,
        pipeline: Pipeline,
        options: RunOptions | None = None,
        log_fn: Any = None,
        app_version: str = "0.0.0",
    ) -> None:
        self.cfg = cfg
        self.run_dir = Path(run_dir)
        self.pipeline = pipeline
        self.options = options or RunOptions()
        self.log_fn = log_fn or (lambda m: None)
        self.app_version = app_version
        self.manifest: RunManifest | None = None

    # ------------------------------------------------------------------ setup

    def prepare(self, input_path: str) -> RunManifest:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        existing = manifest_io.load(self.run_dir)
        cfg_h = config_hash(self.cfg)

        input_id: str | None = None
        input_size: int | None = None
        if input_path:
            p = Path(input_path).resolve()
            if not p.exists():
                raise FileNotFoundError(f"输入文件不存在: {p}")
            st = p.stat()
            input_size = st.st_size
            # 用 path+size+mtime 作为输入身份：对 GB 级视频做全量哈希太慢，
            # 而"换了个文件/文件被改写"在本工程里这两项足够区分。
            input_id = sha256_bytes(f"{p}|{st.st_size}|{st.st_mtime_ns}".encode())

        if existing is not None:
            m = existing
            if m.config_hash != cfg_h:
                # 不整体清空：每个阶段的指纹里含自己的配置片段 + 上游内容哈希，
                # 因此只有真正受影响的阶段会重跑（例如改 burnin.crf 不应重跑 OCR）。
                self.log_fn(
                    f"配置已变更（{m.config_hash[:8]} -> {cfg_h[:8]}），按阶段指纹增量重跑"
                )
            if input_id is not None and m.input_sha256 is not None and m.input_sha256 != input_id:
                self.log_fn("输入视频已变更，probe 开始将全部重跑")
            m.config_hash = cfg_h
            m.app_version = self.app_version
            if input_path:
                m.input_path = str(Path(input_path).resolve())
                m.input_sha256 = input_id
                m.input_size = input_size
        else:
            m = RunManifest(
                run_id=self.run_dir.name,
                created_at=_now(),
                input_path=str(Path(input_path).resolve()) if input_path else "",
                input_sha256=input_id,
                input_size=input_size,
                config_hash=cfg_h,
                app_version=self.app_version,
            )

        # 快照只在第一次写：重跑某个阶段时若用不同 config，绝不能覆盖原始快照，
        # 否则"按原设置重烧"就无从谈起（真实踩过的坑）。
        snapshot = self.run_dir / m.config_snapshot
        if not snapshot.exists():
            dump_used(self.cfg, snapshot)
        else:
            self.log_fn(f"沿用已有 config 快照: {snapshot.name}")
        self.manifest = m
        manifest_io.save(m, self.run_dir)
        return m

    # ------------------------------------------------------------------ run

    def run(self, input_path: str = "") -> RunResult:
        if self.manifest is None:
            self.prepare(input_path)
        assert self.manifest is not None
        started = time.perf_counter()
        outcomes: dict[str, str] = {}
        produced: dict[str, dict[str, Path]] = {}

        for stage in self.pipeline.ordered():
            sid = stage.spec.id
            if self.options.only is not None and sid not in self.options.only:
                outcomes[sid] = "pending"
                continue

            upstream = {d: produced.get(d, self._load_stage_artifacts(d)) for d in stage.spec.deps}
            ctx = StageContext(
                cfg=self.cfg,
                run_dir=self.run_dir,
                stage=stage,
                manifest=self.manifest,
                upstream=upstream,
                log_fn=self.log_fn,
            )
            fp = self._fingerprint(ctx)

            if not self.options.force and self._cache_hit(sid, fp):
                self.log_fn(f"[{sid}] 缓存命中，跳过")
                rec = self.manifest.record(sid)
                rec.stage_version = stage.spec.version
                rec.status = "skipped"
                outcomes[sid] = "skipped"
                produced[sid] = self._load_stage_artifacts(sid)
                manifest_io.save(self.manifest, self.run_dir)
                if self.options.stop_after == sid:
                    break
                continue

            if self.options.dry_run:
                self.log_fn(f"[{sid}] (dry-run) 将执行: {stage.spec.title}")
                outcomes[sid] = "pending"
                continue

            rec = self.manifest.record(sid)
            rec.stage_version = stage.spec.version
            rec.status = "running"
            rec.started_at = _now()
            rec.fingerprint = fp
            manifest_io.save(self.manifest, self.run_dir)
            t0 = time.perf_counter()
            try:
                self.log_fn(f"[{sid}] 执行: {stage.spec.title}")
                arts = stage.run(ctx)
                stage.validate(arts)
            except Exception as exc:
                rec.status = "failed"
                rec.finished_at = _now()
                rec.duration_s = round(time.perf_counter() - t0, 3)
                rec.message = f"{type(exc).__name__}: {exc}"
                outcomes[sid] = "failed"
                manifest_io.save(self.manifest, self.run_dir)
                raise StageError(f"阶段 {sid} 失败: {exc}") from exc

            rec.artifacts = {k: record(k, Path(p), self.run_dir) for k, p in arts.items()}
            rec.status = "done"
            rec.finished_at = _now()
            rec.duration_s = round(time.perf_counter() - t0, 3)
            rec.message = None
            outcomes[sid] = "done"
            produced[sid] = {k: Path(p) for k, p in arts.items()}
            manifest_io.save(self.manifest, self.run_dir)

            if self.options.stop_after == sid:
                break

        elapsed = time.perf_counter() - started
        return RunResult(manifest=self.manifest, outcomes=outcomes, elapsed_s=elapsed)

    # ------------------------------------------------------------------ helpers

    def _fingerprint(self, ctx: StageContext) -> str:
        payload = ctx.fingerprint_payload()
        # upstream 里放的是路径；换成哈希才能反映内容变化
        ups: dict[str, dict[str, str]] = {}
        assert self.manifest is not None
        payload["input"] = self.manifest.input_sha256
        for dep, arts in ctx.upstream.items():
            rec = self.manifest.stages.get(dep)
            if rec is None:
                continue
            ups[dep] = {k: rec.artifacts[k].sha256 for k in arts if k in rec.artifacts}
        payload["upstream"] = ups
        return sha256_bytes(canonical_json(payload).encode("utf-8"))

    def _cache_hit(self, sid: str, fp: str) -> bool:
        assert self.manifest is not None
        rec = self.manifest.stages.get(sid)
        if rec is None or rec.status not in ("done", "skipped"):
            return False
        if rec.fingerprint != fp:
            return False
        if not rec.artifacts:
            return False
        checker = strict_unchanged if self.options.verify else fast_unchanged
        for art in rec.artifacts.values():
            if not checker(art, self.run_dir):
                self.log_fn(f"[{sid}] 产物被外部修改或丢失: {art.rel_path}")
                return False
        return True

    def _load_stage_artifacts(self, sid: str) -> dict[str, Path]:
        assert self.manifest is not None
        rec: StageRecord | None = self.manifest.stages.get(sid)
        if not rec:
            return {}
        return {k: self.run_dir / a.rel_path for k, a in rec.artifacts.items()}


def read_artifact(run_dir: Path, manifest: RunManifest, stage_id: str, key: str) -> Path:
    rec = manifest.stages.get(stage_id)
    if rec is None or key not in rec.artifacts:
        raise CacheError(f"产物不存在: {stage_id}.{key}")
    art: ArtifactRecord = rec.artifacts[key]
    return Path(run_dir) / art.rel_path
