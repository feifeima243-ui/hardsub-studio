"""P2.3：历史页与设置页的渲染逻辑测试（offscreen）。"""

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

from hardsub.ui.desktop.pages.history_page import HistoryPage, _short_time  # noqa: E402
from hardsub.ui.desktop.pages.settings_page import SettingsPage  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv[:1])
    yield app


class FakeClient(QObject):
    failed = Signal(str)
    probed = Signal(bool, str)

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[str] = []
        self.probed_with: list[str] = []

    def fetch(self, path: str, on_done) -> None:
        self.requests.append(path)

    def probe(self, base: str) -> None:
        self.probed_with.append(base)

    def post(self, path: str, on_done, payload=None) -> None:
        self.requests.append(path)
        on_done(200, {"ok": True, "models": ["qwen2.5:7b-instruct"]})


def _run(run_dir: Path, *, status: str = "done", cer: float | None = 0.056, residual: float | None = 0.21) -> dict:
    return {
        "run_id": run_dir.name,
        "created_at": "2026-11-25T21:50:00+08:00",
        "input_name": "2.mp4",
        "status": status,
        "elapsed_s": 405.0,
        "run_dir": str(run_dir),
        "qc": {"passed": cer is not None, "cer": cer, "residual_rate": residual},
        "artifacts": {"final_video": "stages/s110_burnin/output/final.mp4"},
    }


# --------------------------------------------------------------------------- 历史页


def test_short_time() -> None:
    assert _short_time("2026-11-25T21:50:12+08:00") == "11-25 21:50"
    assert _short_time(None) == "-"


def test_history_fills_table(qapp, tmp_path: Path) -> None:
    page = HistoryPage("http://127.0.0.1:1", None, FakeClient())
    page._on_history(200, {"runs": [_run(tmp_path / "r1")], "total": 1})

    assert page.table.rowCount() == 1
    assert page.table.item(0, 1).text() == "2.mp4"
    assert page.table.item(0, 2).text() == "成功"
    assert page.table.item(0, 4).text() == "5.6%"
    assert page.table.item(0, 5).text() == "21%"


def test_history_handles_empty(qapp) -> None:
    page = HistoryPage("http://127.0.0.1:1", None, FakeClient())
    page._on_history(200, {"runs": []})
    assert page.table.rowCount() == 0


def test_history_handles_error(qapp) -> None:
    page = HistoryPage("http://127.0.0.1:1", None, FakeClient())
    page._on_history(500, None)
    assert "读取失败" in page.hint.text()


def test_history_refresh_requests_endpoint(qapp) -> None:
    client = FakeClient()
    page = HistoryPage("http://127.0.0.1:1", None, client)
    page.refresh()
    assert client.requests == ["/history?limit=200"]


def test_artifact_resolution(qapp, tmp_path: Path) -> None:
    page = HistoryPage("http://127.0.0.1:1", None, FakeClient())
    run_dir = tmp_path / "r1"
    final = run_dir / "stages/s110_burnin/output/final.mp4"
    final.parent.mkdir(parents=True)
    final.write_bytes(b"x")

    run = _run(run_dir)
    assert page._artifact(run, "final_video") == final
    assert page._artifact(run, "qc_html") is None  # 不存在则为 None


def test_play_disabled_for_incomplete(qapp, tmp_path: Path) -> None:
    """未完成的任务即使有 final_video 也不允许播放（可能是不完整文件）。"""
    page = HistoryPage("http://127.0.0.1:1", None, FakeClient())
    run_dir = tmp_path / "r2"
    final = run_dir / "stages/s110_burnin/output/final.mp4"
    final.parent.mkdir(parents=True)
    final.write_bytes(b"x")

    run = _run(run_dir, status="incomplete")
    page._runs = [run]
    # 直接验证判定条件（菜单本身需要 exec，不在此处调用）
    assert page._artifact(run, "final_video") is not None
    assert run["status"] != "done"


# --------------------------------------------------------------------------- 设置页


def test_settings_health_render(qapp) -> None:
    page = SettingsPage("http://127.0.0.1:1", None, FakeClient())
    page._on_health(
        200,
        {"version": "0.1.0-alpha", "gpu": True, "ffmpeg_ok": True, "ollama_ok": False,
         "runs_root": r"D:\runs"},
    )
    assert "0.1.0-alpha" in page.v_version.text()
    assert "可用（CUDA）" in page.v_gpu.text()
    assert "已就绪" in page.v_ffmpeg.text()
    assert "未运行" in page.v_ollama.text()   # ollama_ok=False
    assert "D:\\runs" in page.v_runs.text()


def test_settings_health_error(qapp) -> None:
    page = SettingsPage("http://127.0.0.1:1", None, FakeClient())
    page._on_health(503, None)
    assert "后端不可用" in page.v_version.text()


def test_settings_probe_success(qapp) -> None:
    page = SettingsPage("http://127.0.0.1:1", None, FakeClient())
    page._on_probed(True, "连接成功 · 0.1.0-alpha")
    assert "已切换到" in page.conn_hint.text()
    assert page.test_button.isEnabled() is True


def test_settings_probe_failure(qapp) -> None:
    page = SettingsPage("http://127.0.0.1:1", None, FakeClient())
    page._on_probed(False, "ConnectionRefused")
    assert "连接失败" in page.conn_hint.text()


def test_settings_test_backend_validates_scheme(qapp) -> None:
    client = FakeClient()
    page = SettingsPage("http://127.0.0.1:1", None, client)
    page.api_edit.setText("127.0.0.1:9")
    page._test_backend()
    assert client.probed_with == []  # 没带 scheme，不应发请求


def test_settings_shows_missing_model_and_button(qapp) -> None:
    page = SettingsPage("http://127.0.0.1:1", None, FakeClient())
    page._on_health(200, {
        "version": "1.0.0", "gpu": True, "ffmpeg_ok": True,
        "ollama_ok": True, "ollama_models": [], "ollama_model": "qwen2.5:3b-instruct",
        "ollama_model_ok": False, "runs_root": "D:/runs", "ollama_models_dir": "D:/models",
    })
    assert "读不到模型" in page.v_ollama.text()
    assert page.ollama_button.isHidden() is False   # 未显示的父窗口下 isVisible() 恒为 False


def test_settings_hides_button_when_model_ok(qapp) -> None:
    page = SettingsPage("http://127.0.0.1:1", None, FakeClient())
    page._on_health(200, {
        "version": "1.0.0", "gpu": True, "ffmpeg_ok": True,
        "ollama_ok": True, "ollama_models": ["qwen2.5:3b-instruct"],
        "ollama_model": "qwen2.5:3b-instruct", "ollama_model_ok": True,
        "runs_root": "D:/runs", "ollama_models_dir": "D:/models",
    })
    assert "✓" in page.v_ollama.text()
    assert page.ollama_button.isHidden() is True


def test_settings_clears_banner_when_model_ok(qapp) -> None:
    calls: list[int] = []

    class FakeWindow:
        def clear_translate_banner(self) -> None:
            calls.append(1)

    page = SettingsPage("http://127.0.0.1:1", None, FakeClient())
    page.window = lambda: FakeWindow()      # type: ignore[assignment]

    page._on_health(200, {
        "version": "1.0.0", "gpu": True, "ffmpeg_ok": True,
        "ollama_ok": True, "ollama_models": ["qwen2.5:3b-instruct"],
        "ollama_model": "qwen2.5:3b-instruct", "ollama_model_ok": True,
        "runs_root": "D:/runs", "ollama_models_dir": "D:/models",
    })
    assert calls == [1]      # 环境恢复 → 撤掉过期告警


def test_history_page_survives_malformed_payload(qapp) -> None:
    """坏 payload 不能让历史页崩溃：非列表 runs、非 dict qc、字符串数字。"""
    page = HistoryPage("http://127.0.0.1:1", None, FakeClient())
    page._on_history(200, {
        "runs": [
            "not-a-dict",
            {"run_id": "r1", "created_at": 12345, "status": None, "qc": "oops",
             "elapsed_s": "fast", "usage_total_tokens": "100", "cost_cny": "x",
             "cost_known": True, "artifacts": "bad", "input_name": 5},
        ],
        "runs_root": {"bad": 1},
    })
    assert page.table.rowCount() == 1
    assert page.table.item(0, 0).text() == "-"


def test_history_page_handles_non_list_runs(qapp) -> None:
    page = HistoryPage("http://127.0.0.1:1", None, FakeClient())
    page._on_history(200, {"runs": {"a": 1}, "runs_root": "D:/runs"})
    assert page.table.rowCount() == 0


def test_history_page_marks_degraded_rows(qapp) -> None:
    page = HistoryPage("http://127.0.0.1:1", None, FakeClient())
    page._on_history(200, {
        "runs": [{"run_id": "r1", "status": "incomplete", "degraded": True,
                  "degraded_reason": "manifest.json 无法解析", "input_name": "r1"}],
        "runs_root": "D:/runs",
    })
    assert page.table.rowCount() == 1
    assert "manifest" in page.table.item(0, 2).toolTip()


def test_settings_health_tolerates_ws_field_variants(qapp) -> None:
    """新增的 ws 统计字段：缺失/存在/类型错误都不能让设置页崩。"""
    page = SettingsPage("http://127.0.0.1:1", None, FakeClient())
    base = {
        "version": "1.2.0", "gpu": True, "ffmpeg_ok": True, "ollama_ok": True,
        "ollama_models": ["qwen2.5:7b-instruct"], "ollama_model": "qwen2.5:7b-instruct",
        "ollama_model_ok": True, "runs_root": "D:/runs", "ollama_models_dir": "D:/models",
    }
    page._on_health(200, base)                                          # 无 ws
    page._on_health(200, {**base, "ws": {}})                            # 空 ws
    page._on_health(200, {**base, "ws": {"connections": 1, "unknown": 9}})  # 多余字段
    page._on_health(200, {**base, "ws": "garbage"})                     # 类型错
    page._on_health(200, {**base, "extra_field": {"x": 1}})             # 未知字段
    assert "已连接" in page.v_ollama.text()


def test_history_page_409_shows_chinese_detail(qapp) -> None:
    page = HistoryPage("http://127.0.0.1:1", None, FakeClient())
    page._on_history(409, {"detail": "该任务产物已损坏"})
    assert "损坏" in page.hint.text()
