"""字幕编辑 / 重烧接口与 output/ 产物测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hardsub.server.app import create_app
from hardsub.server.jobs import JobManager
from hardsub.server.history import summarize_run


def _fake_run(root: Path, run_id: str = "run1", *, with_source: bool = True,
              with_clean: bool = False) -> Path:
    run = root / run_id
    seg_dir = run / "stages" / "s70_translate" / "segments"
    seg_dir.mkdir(parents=True)

    video = root / f"{run_id}_src.mp4"
    if with_source:
        video.write_bytes(b"x")
    if with_clean:
        clean = run / "stages" / "s100_mux" / "clean" / "clean_av.mp4"
        clean.parent.mkdir(parents=True, exist_ok=True)
        clean.write_bytes(b"x")
    (run / "manifest.json").write_text(
        json.dumps({"run_id": run_id, "input_path": str(video), "stages": {}}),
        encoding="utf-8",
    )
    (seg_dir / "segments_tgt.json").write_text(
        json.dumps(
            {
                "segments": [
                    {"segment_id": "s0001", "start": 1.0, "end": 2.0, "translated_text": "Hello"},
                    {"segment_id": "s0002", "start": 2.5, "end": 3.5, "translated_text": "World"},
                ]
            }
        ),
        encoding="utf-8",
    )
    out = run / "output"
    out.mkdir()
    (out / "final.mp4").write_bytes(b"x")
    (out / "tgt.srt").write_text("1\n", encoding="utf-8")
    return run


@pytest.fixture()
def api(tmp_path: Path, monkeypatch):
    # 关键：`/config/data-dir` 会写真实 %LOCALAPPDATA%，测试必须隔离
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    monkeypatch.delenv("HSR_DATA_HOME", raising=False)
    runs = tmp_path / "runs"
    runs.mkdir()
    _fake_run(runs)
    # argv_builder 换成假命令，避免真的跑流水线
    mgr = JobManager(
        runs_root=runs,
        cwd=tmp_path,
        argv_builder=lambda job: [sys.executable, "-u", "-c", "print('reburn ok')"],
    )
    app = create_app(runs_root=runs, probe=False, job_manager=mgr)
    client = TestClient(app)
    yield client, runs, mgr
    mgr.shutdown()


def test_read_subtitles(api) -> None:
    client, _, _ = api
    data = client.get("/runs/run1/subtitles").json()
    assert len(data["segments"]) == 2
    assert data["segments"][0]["text"] == "Hello"


def test_reburn_updates_file_and_submits(api) -> None:
    client, runs, _ = api
    resp = client.post(
        "/runs/run1/reburn",
        json={
            "segments": [
                {"segment_id": "s0001", "start": 1.1, "end": 2.2, "text": "Hello edited"},
            ]
        },
    )
    assert resp.status_code in (200, 202), resp.text
    assert resp.json()["state"] in ("queued", "running")

    saved = json.loads(
        (runs / "run1" / "stages" / "s70_translate" / "segments" / "segments_tgt.json").read_text(encoding="utf-8")
    )
    by_id = {s["segment_id"]: s for s in saved["segments"]}
    assert by_id["s0001"]["translated_text"] == "Hello edited"
    assert by_id["s0001"]["start"] == pytest.approx(1.1)
    assert by_id["s0002"]["translated_text"] == "World"   # 未编辑的不动


def test_reburn_unknown_run(api) -> None:
    client, _, _ = api
    resp = client.post("/runs/nope/reburn", json={"segments": []})
    assert resp.status_code == 404


def test_history_exposes_output_video(api) -> None:
    client, runs, _ = api
    run = summarize_run(runs / "run1")
    assert "output_video" in run.artifacts
    assert run.artifacts["output_video"] == "output/final.mp4"


def test_new_bottom_mode_configured() -> None:
    from hardsub.config import load_config

    cfg = load_config(None)
    assert cfg.burnin.mode in ("inpaint", "semi_transparent", "new_bottom")
    assert cfg.burnin.bottom_gap_px >= 0


def test_reburn_works_without_source_video(tmp_path: Path) -> None:
    """用户删掉原片后，仍能用 clean_av 重烧。"""
    runs = tmp_path / "runs"
    runs.mkdir()
    _fake_run(runs, "run2", with_source=False, with_clean=True)

    mgr = JobManager(
        runs_root=runs,
        cwd=tmp_path,
        argv_builder=lambda job: [sys.executable, "-u", "-c", "print('ok')"],
    )
    client = TestClient(create_app(runs_root=runs, probe=False, job_manager=mgr))
    try:
        resp = client.post("/runs/run2/reburn", json={"segments": []})
        assert resp.status_code in (200, 202), resp.text
    finally:
        mgr.shutdown()


def test_reburn_without_any_video_is_400(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    _fake_run(runs, "run3", with_source=False, with_clean=False)
    mgr = JobManager(
        runs_root=runs, cwd=tmp_path,
        argv_builder=lambda job: [sys.executable, "-u", "-c", "print('ok')"],
    )
    client = TestClient(create_app(runs_root=runs, probe=False, job_manager=mgr))
    try:
        assert client.post("/runs/run3/reburn", json={"segments": []}).status_code == 400
    finally:
        mgr.shutdown()


# --------------------------------------------------------------------------- 编辑器 UI


def test_editor_dialog_loads_rows() -> None:
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from hardsub.ui.desktop.dialogs.subtitle_editor import SubtitleEditorDialog

    app = QApplication.instance() or QApplication([])

    class FakeClient:
        def __init__(self):
            self.posted = []

        def fetch(self, path, cb):
            cb(200, {"run_id": "r1", "video_path": "", "segments": [
                {"segment_id": "s0001", "start": 1.0, "end": 2.0, "text": "Hello"},
                {"segment_id": "s0002", "start": 3.0, "end": 4.5, "text": "World"},
            ]})

        def post_json(self, path, body, cb):
            self.posted.append((path, body))
            cb(202, {"state": "queued"})

    client = FakeClient()
    dlg = SubtitleEditorDialog("http://127.0.0.1:1", client, "r1")
    assert dlg.table.rowCount() == 2
    assert dlg.table.item(1, 2).text() == "World"
    assert dlg.save_button.isEnabled() is True

    # 点第一行会 seek（无媒体时不崩）
    dlg._seek_to_row(0, 0)

    # 保存会提交到 reburn 接口
    dlg._collect = lambda: [{"segment_id": "s0001", "start": 1.0, "end": 2.0, "text": "Hi"}]
    dlg._save()
    assert client.posted and client.posted[0][0] == "/runs/r1/reburn"
    assert client.posted[0][1]["segments"][0]["text"] == "Hi"
    dlg.player.stop()
    app.processEvents()


def test_replace_all_can_add_and_delete(api) -> None:
    """编辑器的合并/拆分/插入/删除 = 全量替换：新增行要能落库，被删的行要消失。"""
    client, runs, _ = api
    resp = client.post(
        "/runs/run1/reburn",
        json={
            "replace_all": True,
            "segments": [
                {"segment_id": "s0001", "start": 1.0, "end": 3.5, "text": "Hello World"},  # 合并
                {"segment_id": "s0001", "start": 1.0, "end": 1.8, "text": "Hello"},        # 拆分前半
                {"segment_id": "s0009", "start": 9.0, "end": 10.0, "text": "Inserted"},    # 新增
            ],
        },
    )
    assert resp.status_code in (200, 202), resp.text

    saved = json.loads(
        (runs / "run1" / "stages" / "s70_translate" / "segments" / "segments_tgt.json").read_text(encoding="utf-8")
    )
    ids = [s["segment_id"] for s in saved["segments"]]
    assert "s0002" not in ids                      # 被删除
    assert "s0009" in ids                          # 新增行落库
    by_id = {s["segment_id"]: s for s in saved["segments"]}
    assert by_id["s0009"]["translated_text"] == "Inserted"
    assert by_id["s0009"]["bbox"]                  # 新行继承模板 bbox，不会因为缺字段校验失败
    assert by_id["s0003"] if "s0003" in by_id else True


def test_editor_409_shows_corrupt_message() -> None:
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from hardsub.ui.desktop.dialogs.subtitle_editor import SubtitleEditorDialog

    app = QApplication.instance() or QApplication([])

    class Fake409:
        def fetch(self, path, cb):
            cb(409, {"detail": "字幕文件损坏，无法编辑"})

        def post_json(self, path, body, cb):
            cb(409, {"detail": "字幕文件损坏，无法重烧"})

    dlg = SubtitleEditorDialog("http://127.0.0.1:1", Fake409(), "r1")
    assert "损坏" in dlg.hint.text()
    assert "无法读取" in dlg.hint.text()

    dlg._on_saved(409, {"detail": "字幕文件损坏，无法重烧"})
    assert "无法重烧" in dlg.hint.text()
    dlg.player.stop()
    app.processEvents()
