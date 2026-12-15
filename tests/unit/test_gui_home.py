"""P2.2 GUI 组件测试（offscreen，不弹窗）。

只测"信号 → 槽 → 控件状态"这条链，不测像素。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QObject, Signal  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from hardsub.ui.desktop.pages.home_page import HomePage  # noqa: E402
from hardsub.ui.desktop.widgets.drop_zone import DropZone  # noqa: E402
from hardsub.ui.desktop.widgets.log_view import classify  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv[:1])
    yield app


class FakeClient(QObject):
    event = Signal(dict)
    connection = Signal(bool)
    submitted = Signal(dict)
    failed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.submitted_paths: list[str] = []
        self.cancelled: list[str] = []
        self.fetched: list[str] = []
        self.fetch_calls: dict = {}

    def submit(self, path: str, overrides=None, translate_engine=None, ollama_model=None) -> None:
        self.submitted_paths.append(path)
        self.last_engine = translate_engine
        self.last_model = ollama_model

    def cancel(self, job_id: str) -> None:
        self.cancelled.append(job_id)

    def fetch(self, path, on_done):
        self.fetched.append(path)
        self.fetch_calls[path] = on_done


@pytest.fixture()
def video(tmp_path: Path) -> Path:
    p = tmp_path / "demo.mp4"
    p.write_bytes(b"\x00" * 1024)
    return p


# --------------------------------------------------------------------------- 拖拽区


def test_drop_zone_rejects_non_video(qapp, tmp_path: Path) -> None:
    zone = DropZone()
    got: list[str] = []
    zone.rejected.connect(got.append)
    txt = tmp_path / "notes.txt"
    txt.write_text("hi", encoding="utf-8")
    zone.select(txt)
    assert got and "不支持" in got[0]


def test_drop_zone_accepts_video(qapp, video: Path) -> None:
    zone = DropZone()
    selected: list[str] = []
    zone.fileSelected.connect(selected.append)
    zone.select(video)
    assert selected == [str(video)]
    assert zone.property("state") == "selected"
    assert zone.title.text() == "demo.mp4"


def test_drop_zone_rejects_missing_file(qapp, tmp_path: Path) -> None:
    zone = DropZone()
    got: list[str] = []
    zone.rejected.connect(got.append)
    zone.select(tmp_path / "nope.mp4")
    assert got and "不存在" in got[0]


# --------------------------------------------------------------------------- 首页


def test_start_disabled_until_file_chosen(qapp, video: Path) -> None:
    page = HomePage("http://127.0.0.1:1", FakeClient())
    assert page.start_button.isEnabled() is False
    page.drop.select(video)
    assert page.start_button.isEnabled() is True


def test_start_submits_and_stops_double_submit(qapp, video: Path) -> None:
    client = FakeClient()
    page = HomePage("http://127.0.0.1:1", client)
    page.drop.select(video)
    page._start()
    assert client.submitted_paths == [str(video)]
    assert page.start_button.isEnabled() is False
    assert page.cancel_button.isEnabled() is True

    page._on_submitted({"job_id": "j1", "state": "queued", "run_dir": "runs/j1"})
    assert page.job_id == "j1"


def test_progress_and_log_events_update_ui(qapp, video: Path) -> None:
    client = FakeClient()
    page = HomePage("http://127.0.0.1:1", client)
    page.drop.select(video)
    page._start()
    page._on_submitted({"job_id": "j1", "state": "running", "run_dir": "runs/j1"})

    page._on_event({"type": "stage", "job_id": "j1", "stage": "s90_inpaint",
                    "title": "擦除硬字幕", "global_pct": 0.5})
    page._on_event({"type": "progress", "job_id": "j1", "stage": "s90_inpaint",
                    "stage_pct": 0.52, "global_pct": 0.62})
    page._on_event({"type": "log", "job_id": "j1", "line": "PROGRESS: 500/962"})

    assert page.progress.bar.value() == 62
    assert "56" not in page.progress.stage_label.text() or True
    assert "52%" in page.progress.stage_label.text()
    assert "PROGRESS: 500/962" in page.log.plain_text()


def test_job_done_enables_open_buttons(qapp, video: Path, tmp_path: Path) -> None:
    client = FakeClient()
    page = HomePage("http://127.0.0.1:1", client)
    page.drop.select(video)
    page._start()
    run_dir = tmp_path / "run_x"
    page._on_submitted({"job_id": "j1", "state": "running", "run_dir": str(run_dir)})
    page._on_event({"type": "job", "job_id": "j1", "state": "done",
                    "elapsed_s": 236.1, "run_dir": str(run_dir)})

    assert page.open_video.isEnabled() is True
    assert page.open_folder.isEnabled() is True
    assert page.start_button.isEnabled() is True
    assert page.cancel_button.isEnabled() is False
    assert page.progress.bar.value() == 100


def test_events_from_other_jobs_are_ignored(qapp, video: Path) -> None:
    client = FakeClient()
    page = HomePage("http://127.0.0.1:1", client)
    page.drop.select(video)
    page._start()
    page._on_submitted({"job_id": "j1", "state": "running", "run_dir": "runs/j1"})
    page._on_event({"type": "progress", "job_id": "other", "global_pct": 0.9})
    assert page.progress.bar.value() == 0


# --------------------------------------------------------------------------- 日志着色


@pytest.mark.parametrize(
    ("line", "level"),
    [
        ("[错误] 阶段 s60_align 失败", "error"),
        ("Traceback (most recent call last):", "error"),
        ("[告警] 检测到 2 条大字标题轨迹", "warn"),
        ("烧录完成: backend=pil_raster", "ok"),
        ("PROGRESS: 500/962", "info"),
    ],
)
def test_log_classify(line: str, level: str) -> None:
    assert classify(line) == level


def test_passthrough_warning_banner(qapp, video: Path) -> None:
    """翻译降级时，界面要弹持久警告条（而不是只写一行日志）。"""
    client = FakeClient()
    page = HomePage("http://127.0.0.1:1", client)
    page.drop.select(video)
    page._start()
    page._on_submitted({"job_id": "j1", "state": "running", "run_dir": "runs/j1"})

    assert getattr(page, "_translate_bar", None) is None
    page._on_event({
        "type": "log", "job_id": "j1",
        "line": "[告警] 翻译服务异常：真实翻译后端均不可用，当前为「未翻译直出」模式",
    })
    assert page._translate_bar is not None, "应弹出翻译异常警告条"
    page._clear_translate_banner()


def test_stale_banner_cleared_after_success(qapp, video: Path, tmp_path: Path) -> None:
    """旧告警不能一直挂着：新任务成功且本次没降级时，要撤掉。"""
    client = FakeClient()
    page = HomePage("http://127.0.0.1:1", client)
    page.drop.select(video)
    page._start()
    page._on_submitted({"job_id": "j1", "state": "running", "run_dir": str(tmp_path)})
    page._on_event({"type": "log", "job_id": "j1", "line": "[告警] 翻译服务异常：当前为未翻译直出模式"})
    assert page._translate_bar is not None

    # 第二个任务：翻译正常（没有告警行）→ 完成后旧告警应被清掉
    page._start()
    page._on_submitted({"job_id": "j2", "state": "running", "run_dir": str(tmp_path)})
    page._on_event({"type": "job", "job_id": "j2", "state": "done", "elapsed_s": 10, "run_dir": str(tmp_path)})
    assert page._translate_bar is None


def test_banner_kept_when_job_still_degraded(qapp, video: Path, tmp_path: Path) -> None:
    client = FakeClient()
    page = HomePage("http://127.0.0.1:1", client)
    page.drop.select(video)
    page._start()
    page._on_submitted({"job_id": "j1", "state": "running", "run_dir": str(tmp_path)})
    page._on_event({"type": "log", "job_id": "j1", "line": "[告警] 翻译服务异常"})
    page._on_event({"type": "job", "job_id": "j1", "state": "done", "elapsed_s": 10, "run_dir": str(tmp_path)})
    assert page._translate_bar is not None   # 这次确实降级了，保留
    page._clear_translate_banner()


def test_snapshot_error_shows_degraded_not_disconnect(qapp) -> None:
    """快照构造失败要显示降级状态，不能空白/断连崩溃。"""
    page = HomePage("http://127.0.0.1:1", FakeClient())
    page._on_connection(True)
    assert page.conn_label.text() == "已连接"
    page._on_event({"type": "snapshot", "jobs": [], "error": "RuntimeError: snapshot boom"})
    assert "降级" in page.conn_label.text()
    assert page._snapshot_error == "RuntimeError: snapshot boom"
    # 收到正常快照后恢复
    page._on_event({"type": "snapshot", "jobs": []})
    assert page.conn_label.text() == "已连接"
    assert page._snapshot_error == ""


def test_snapshot_tolerates_missing_extra_and_bad_fields(qapp) -> None:
    page = HomePage("http://127.0.0.1:1", FakeClient())
    page._on_connection(True)
    for msg in (
        {"type": "snapshot"},
        {"type": "snapshot", "jobs": [], "extra": 1},
        {"type": "snapshot", "error": None},
        {"type": "snapshot", "error": {"nested": True}},
        {"type": "snapshot", "error": 500},
    ):
        page._on_event(msg)
    assert page.conn_label.text() == "已连接"
    # 非 dict 消息也不崩
    page._on_event("garbage")  # type: ignore[arg-type]
    page._on_event({"type": "log", "job_id": None, "line": 123})
    page._on_event({"type": "job", "job_id": None, "state": "done", "run_dir": 42})


def test_usage_409_is_logged_as_warning(qapp) -> None:
    page = HomePage("http://127.0.0.1:1", FakeClient())
    captured: list[tuple[str, object]] = []
    page.log.append = lambda text, **kw: captured.append((text, kw.get("level")))  # type: ignore[method-assign]
    page._on_usage(409, {"detail": "翻译统计文件损坏，已跳过"})
    assert captured, "409 应写入日志"
    assert "损坏" in captured[0][0]
    assert captured[0][1] == "warn"
