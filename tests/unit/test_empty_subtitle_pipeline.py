"""无硬字幕视频的端到端阶段回归：

- s70 translate 在 0 条字幕时不再抛 StageError，而是产出空字幕继续；
- s110 的 build_ass 在 0 条字幕时不 IndexError（返回合法空 ASS）。
"""

from __future__ import annotations

import json
from pathlib import Path

from hardsub.config import load_config
from hardsub.contracts.media import VideoMeta, VideoStream
from hardsub.contracts.reports import ArtifactRecord, RunManifest, StageRecord
from hardsub.contracts.subtitles import Subtitles
from hardsub.orchestrator.stage import StageContext
from hardsub.stages.translate import TranslateStage
from hardsub.subs.ass import build_ass

ROOT = Path(__file__).resolve().parents[2]


def _meta() -> VideoMeta:
    return VideoMeta(
        path="v.mp4", duration_s=1.0, size_bytes=1,
        video=VideoStream(width=320, height=176, fps=30.0),
        display_width=320, display_height=176, fps=30.0,
    )


def test_translate_zero_segments_produces_empty_outputs(tmp_path: Path) -> None:
    cfg = load_config(ROOT / "configs" / "default.yaml")
    meta = _meta()

    probe = tmp_path / "stages" / "s00_probe" / "meta.json"
    probe.parent.mkdir(parents=True)
    probe.write_text(meta.model_dump_json(), encoding="utf-8")

    seg_file = tmp_path / "stages" / "s60_align" / "segments" / "segments_final.json"
    seg_file.parent.mkdir(parents=True)
    seg_file.write_text(Subtitles(video=meta, segments=[]).model_dump_json(), encoding="utf-8")

    manifest = RunManifest(run_id="r1", created_at="2026-12-15T00:00:00", input_path="", config_hash="x")
    rec: StageRecord = manifest.record("s00_probe")
    rec.stage_version = "2"
    rec.artifacts["meta"] = ArtifactRecord(
        key="meta", rel_path="stages/s00_probe/meta.json", sha256="0" * 64, bytes=probe.stat().st_size
    )

    logs: list[str] = []
    stage = TranslateStage()
    ctx = StageContext(
        cfg=cfg, run_dir=tmp_path, stage=stage, manifest=manifest,
        upstream={"s60_align": {"segments_final": seg_file}}, log_fn=logs.append,
    )
    arts = stage.run(ctx)

    out = Subtitles.model_validate_json(Path(arts["segments_tgt"]).read_text(encoding="utf-8"))
    assert out.segments == []
    assert Path(arts["tgt_srt"]).read_text(encoding="utf-8") == ""
    report = json.loads(Path(arts["report"]).read_text(encoding="utf-8"))
    assert report["n_segments"] == 0
    assert report["backend"] == "skipped-empty"
    assert any("未检测到任何硬字幕" in line for line in logs)
    # 契约校验通过（空字幕是合法 Subtitles）
    stage.validate(arts)


def test_build_ass_empty_segments_does_not_crash() -> None:
    ass = build_ass([], width=720, height=1280, font_name="Arial")
    assert "[Script Info]" in ass
    assert "Dialogue:" not in ass
