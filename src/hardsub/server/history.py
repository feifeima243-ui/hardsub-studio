"""扫描 `runs/` 目录，产出历史列表（P1.1）。

设计原则：**任何一个 run 坏掉都不能让整个列表失败**。
manifest 缺失、JSON 损坏、字段类型不对——一律降级为该 run 标记 `incomplete`
（`degraded=True` + `degraded_reason`），而不是抛异常把 `/history` 打成 500。
"""

from __future__ import annotations

import json
import logging
import math
import time
from pathlib import Path

from .schemas import QcSummary, RunSummary

logger = logging.getLogger(__name__)

STAGES_TOTAL = 13

# 与 contracts/reports.py::StageStatus 对齐：
# done/skipped 都算"该阶段已就绪"（skipped = 缓存命中）
COMPLETE_STATUS = {"done", "skipped"}
FAILED_STATUS = {"failed"}
RUNNING_STATUS = {"running"}

# 逻辑名 → 相对路径（与各 stage 的产物落点一致）
ARTIFACT_PATHS: dict[str, str] = {
    # output/ 是给用户看的"成品目录"（S110 会复制一份过去）
    "output_video": "output/final.mp4",
    "output_srt": "output/tgt.srt",
    "output_dir": "output",
    "final_video": "stages/s110_burnin/output/final.mp4",
    "clean_video": "stages/s100_mux/clean/clean_av.mp4",
    "qc_html": "stages/s120_qc/qc/qc_report.html",
    "qc_json": "stages/s120_qc/qc/qc_report.json",
    "target_srt": "stages/s70_translate/subs/tgt.srt",
    "target_ass": "stages/s110_burnin/subs/tgt.ass",
    "source_json": "stages/s60_align/segments/segments_final.json",
}


STALE_RUNNING_S = 600.0

# 同一个坏 run 在轮询 /history 时只告警一次，避免刷屏
_WARNED: set[tuple[str, str]] = set()


# --------------------------------------------------------------------------- 类型收敛


def _as_str(value: object) -> str | None:
    """只接受字符串；其它类型（数字、dict…）一律视为无。"""
    return value if isinstance(value, str) and value.strip() else None


def _as_number(value: object) -> float | None:
    """接受 int/float，排除 bool 与 NaN/Inf；字符串不做隐式转换。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _as_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list_len(value: object) -> int:
    return len(value) if isinstance(value, (list, tuple)) else 0


def _age_seconds(run_dir: Path) -> float:
    try:
        return max(0.0, time.time() - (run_dir / "manifest.json").stat().st_mtime)
    except OSError:
        return float("inf")


def _read_json(path: Path) -> dict | None:
    """读 JSON；文件缺失/损坏/顶层不是 object 都返回 None（不抛）。"""
    try:
        with path.open(encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _qc_summary(run_dir: Path) -> QcSummary | None:
    data = _read_json(run_dir / ARTIFACT_PATHS["qc_json"])
    if not data:
        return None
    metrics = _as_dict(data.get("metrics"))
    try:
        return QcSummary(
            passed=bool(data.get("passed")),
            cer=_as_number(metrics.get("readback_cer_mean")),
            residual_rate=_as_number(metrics.get("residual_rate")),
            n_segments=_as_int(metrics.get("n_segments")),
            issues=_as_list_len(data.get("issues")),
        )
    except ValueError:
        return None


def _usage_summary(run_dir: Path) -> dict:
    """读取 s70 的 translate_stats.json；没有/坏掉就返回空 dict。"""
    data = _read_json(run_dir / "stages" / "s70_translate" / "translate" / "translate_stats.json")
    if not data:
        return {}
    usage = _as_dict(data.get("usage"))
    cost = _as_dict(data.get("cost"))
    return {
        "usage_total_tokens": _as_int(usage.get("total_tokens")),
        "usage_prompt_tokens": _as_int(usage.get("prompt_tokens")),
        "usage_completion_tokens": _as_int(usage.get("completion_tokens")),
        "cost_usd": _as_number(cost.get("usd")),
        "cost_cny": _as_number(cost.get("cny")),
        "cost_model": _as_str(cost.get("model")),
        "cost_known": bool(cost.get("known")),
    }


def _qc_contract_warnings(run_dir: Path) -> list[str]:
    """对历史 qc 报告做非严格校验；异常/失败都只返回告警，不让接口炸掉。"""
    path = run_dir / ARTIFACT_PATHS["qc_json"]
    if not path.is_file():
        return []
    try:
        from ..contracts.reports import QCReport
        from ..orchestrator.stage import validate_artifact

        return validate_artifact(
            path, QCReport, stage_id="s120_qc", artifact="report_json", strict=False,
        )
    except Exception as exc:  # noqa: BLE001 - 校验器本身异常也不能影响历史列表
        return [f"阶段 s120_qc 的产物 report_json 校验器异常：{type(exc).__name__}: {exc}"]


def _artifacts(run_dir: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for name, rel in ARTIFACT_PATHS.items():
        try:
            if (run_dir / rel).is_file():
                found[name] = rel
        except OSError:
            continue
    return found


def _degraded(run_dir: Path, reason: str) -> RunSummary:
    """坏 run 的降级摘要：保证列表里能看到它，但不会让接口报错。"""
    return RunSummary(
        run_id=run_dir.name,
        created_at=None,
        input_name=run_dir.name,
        run_dir=str(run_dir.resolve()) if run_dir.exists() else str(run_dir),
        status="incomplete",
        stages_done=0,
        stages_total=STAGES_TOTAL,
        degraded=True,
        degraded_reason=reason[:300],
    )


def _warn_once(run_dir: Path, reason: str) -> None:
    signature = (str(run_dir), reason[:80])
    if signature in _WARNED:
        return
    _WARNED.add(signature)
    logger.warning("历史记录降级 run=%s: %s", run_dir.name, reason)


def summarize_run(run_dir: Path) -> RunSummary:
    manifest = _read_json(run_dir / "manifest.json") or {}
    degraded_reason: str | None = None
    if not manifest and (run_dir / "manifest.json").is_file():
        degraded_reason = "manifest.json 无法解析"
    stages = manifest.get("stages") or {}
    if not isinstance(stages, dict):
        stages = {}
        degraded_reason = degraded_reason or "manifest.stages 不是对象"

    done = sum(1 for s in stages.values() if isinstance(s, dict) and s.get("status") in COMPLETE_STATUS)
    statuses = {s.get("status") for s in stages.values() if isinstance(s, dict)}

    if statuses & FAILED_STATUS:
        status = "failed"
    elif statuses & RUNNING_STATUS:
        # 进程被 kill 后 manifest 会残留 running：超过 10 分钟没动过就视为中断，
        # 否则历史列表里会挂着一堆"进行中"，用户以为还在跑。
        stale = _age_seconds(run_dir) > STALE_RUNNING_S
        status = "incomplete" if stale else "running"
    elif done >= STAGES_TOTAL:
        status = "done"
    else:
        status = "incomplete"

    elapsed = 0.0
    has_elapsed = False
    for s in stages.values():
        if isinstance(s, dict):
            value = _as_number(s.get("duration_s"))
            if value is not None:
                elapsed += value
                has_elapsed = True

    # 历史读取路径的契约校验：失败只记告警/标 degraded，绝不抛异常
    qc_warnings = _qc_contract_warnings(run_dir)
    if qc_warnings:
        degraded_reason = (degraded_reason + "；" if degraded_reason else "") + "；".join(qc_warnings)[:300]

    input_path = _as_str(manifest.get("input_path"))
    created_at = _as_str(manifest.get("created_at"))
    return RunSummary(
        run_id=_as_str(manifest.get("run_id")) or run_dir.name,
        created_at=created_at,
        input_name=Path(input_path).name if input_path else run_dir.name,
        input_path=input_path,
        app_version=_as_str(manifest.get("app_version")),
        run_dir=str(run_dir.resolve()),
        status=status,
        elapsed_s=round(elapsed, 1) if has_elapsed else None,
        stages_done=done,
        stages_total=STAGES_TOTAL,
        qc=_qc_summary(run_dir),
        artifacts=_artifacts(run_dir),
        degraded=degraded_reason is not None,
        degraded_reason=degraded_reason,
        **_usage_summary(run_dir),
    )


def scan_runs(runs_root: str | Path, *, limit: int = 50) -> list[RunSummary]:
    """按创建时间倒序列出 run；坏目录降级为 degraded 摘要而不是报错。"""
    root = Path(runs_root)
    if not root.is_dir():
        return []

    try:
        children = list(root.iterdir())
    except OSError:
        return []

    entries: list[tuple[float, RunSummary]] = []
    for child in children:
        try:
            if not child.is_dir() or child.name.startswith("."):
                continue
            if not (child / "manifest.json").is_file():
                continue
            try:
                summary = summarize_run(child)
            except Exception as exc:  # noqa: BLE001 - 单个 run 坏不能拖垮列表
                reason = f"{type(exc).__name__}: {exc}"
                _warn_once(child, reason)
                summary = _degraded(child, reason)

            # 排序键：优先 manifest.created_at，缺失则用目录 mtime
            key = 0.0
            if summary.created_at:
                from datetime import datetime

                try:
                    key = datetime.fromisoformat(summary.created_at).timestamp()
                except (ValueError, TypeError):
                    key = 0.0
            if key == 0.0:
                try:
                    key = child.stat().st_mtime
                except OSError:
                    key = 0.0
            entries.append((key, summary))
        except Exception as exc:  # noqa: BLE001 - 连 is_dir 都失败时直接跳过该条目
            _warn_once(child, f"{type(exc).__name__}: {exc}")
            continue

    entries.sort(key=lambda pair: pair[0], reverse=True)
    return [s for _, s in entries[: max(0, limit)]]
