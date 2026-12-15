"""一次性回放：用"拟接入的契约校验器"扫描已有 run 产物。

不进主链路。用法：
    python tools/replay_contract_validation.py [--runs runs] [--runs E:/hardsub-studio/runs]

输出：
- 按产物 / schema_version 分组的通过、失败统计；
- 失败明细（run_id、产物名、错误字段路径）。
退出码：全部通过 0，否则 1。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pydantic import ValidationError  # noqa: E402

from hardsub.contracts.base import SCHEMA_VERSION  # noqa: E402
from hardsub.contracts.media import VideoMeta  # noqa: E402
from hardsub.contracts.reports import QCReport  # noqa: E402
from hardsub.contracts.subtitles import Subtitles  # noqa: E402

# 拟接入清单（与 StageSpec.validators 将保持一致）
TARGETS: list[tuple[str, str, type]] = [
    ("s00_probe", "meta", VideoMeta),
    ("s40_segment", "segments", Subtitles),
    ("s60_align", "segments_final", Subtitles),
    ("s70_translate", "segments_tgt", Subtitles),
    ("s120_qc", "report_json", QCReport),
]

_DEFAULT_PATHS = {
    ("s00_probe", "meta"): "stages/s00_probe/meta.json",
    ("s40_segment", "segments"): "stages/s40_segment/segments/segments_src.json",
    ("s60_align", "segments_final"): "stages/s60_align/segments/segments_final.json",
    ("s70_translate", "segments_tgt"): "stages/s70_translate/segments/segments_tgt.json",
    ("s120_qc", "report_json"): "stages/s120_qc/qc/qc_report.json",
}


def _format_errors(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors()[:6]:
        loc = ".".join(str(x) for x in err.get("loc", ())) or "<root>"
        parts.append(f"{loc}: {err.get('msg')}")
    if len(exc.errors()) > 6:
        parts.append(f"...(+{len(exc.errors()) - 6} more)")
    return "; ".join(parts)


def _artifact_path(run_dir: Path, manifest: dict, stage_id: str, key: str) -> Path | None:
    stages = manifest.get("stages")
    if isinstance(stages, dict):
        rec = stages.get(stage_id)
        if isinstance(rec, dict):
            arts = rec.get("artifacts")
            if isinstance(arts, dict) and isinstance(arts.get(key), dict):
                rel = arts[key].get("rel_path")
                if isinstance(rel, str) and rel:
                    return run_dir / rel
    rel = _DEFAULT_PATHS.get((stage_id, key))
    return run_dir / rel if rel else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", action="append", default=None, help="runs 目录（可多次指定）")
    args = ap.parse_args()
    roots = [Path(x) for x in (args.runs or ["runs"])]

    grouped: dict[tuple[str, str], dict[str, int]] = {}
    failures: list[dict] = []
    skipped: list[dict] = []
    checked = 0

    for root in roots:
        if not root.is_dir():
            print(f"[skip] runs 目录不存在: {root}")
            continue
        for run_dir in sorted(p for p in root.iterdir() if p.is_dir()):
            manifest_path = run_dir / "manifest.json"
            if not manifest_path.is_file():
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict):
                    manifest = {}
            except (OSError, ValueError):
                skipped.append({"run": run_dir.name, "reason": "manifest.json 无法解析"})
                continue

            for stage_id, key, model in TARGETS:
                path = _artifact_path(run_dir, manifest, stage_id, key)
                if path is None or not path.is_file():
                    continue
                checked += 1
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    failures.append({"run": run_dir.name, "artifact": f"{stage_id}.{key}",
                                     "version": "?", "error": f"JSON 解析失败: {exc}"})
                    continue

                version = data.get("schema_version") if isinstance(data, dict) else None
                bucket = grouped.setdefault((f"{stage_id}.{key}", str(version if version is not None else "missing")),
                                            {"pass": 0, "fail": 0})
                if version is not None and version != SCHEMA_VERSION:
                    # 旧版本：按规则跳过严格校验并明确提示（不按新 schema 猜）
                    bucket["fail"] += 1
                    failures.append({"run": run_dir.name, "artifact": f"{stage_id}.{key}", "version": str(version),
                                     "error": f"旧版本产物 schema_version={version}，当前={SCHEMA_VERSION}：跳过严格校验"})
                    continue
                try:
                    model.model_validate(data)
                    bucket["pass"] += 1
                except ValidationError as exc:
                    bucket["fail"] += 1
                    failures.append({"run": run_dir.name, "artifact": f"{stage_id}.{key}",
                                     "version": str(version), "error": _format_errors(exc)})
                except Exception as exc:  # noqa: BLE001
                    bucket["fail"] += 1
                    failures.append({"run": run_dir.name, "artifact": f"{stage_id}.{key}",
                                     "version": str(version), "error": f"{type(exc).__name__}: {exc}"})

    print(f"\n扫描目录: {', '.join(str(r) for r in roots)}")
    print(f"共检查产物 {checked} 个；通过 {sum(v['pass'] for v in grouped.values())}，"
          f"失败 {sum(v['fail'] for v in grouped.values())}，跳过 run {len(skipped)}")

    print("\n按产物 / schema_version 分组：")
    for (artifact, version), counts in sorted(grouped.items()):
        print(f"  {artifact:<28} schema_version={version:<8} pass={counts['pass']:<3} fail={counts['fail']}")

    if failures:
        print("\n失败明细：")
        for item in failures:
            print(f"  run={item['run']:<24} artifact={item['artifact']:<28} "
                  f"schema_version={item['version']:<6} error={item['error']}")
    if skipped:
        print("\n跳过的 run：")
        for item in skipped:
            print(f"  run={item['run']}: {item['reason']}")

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
