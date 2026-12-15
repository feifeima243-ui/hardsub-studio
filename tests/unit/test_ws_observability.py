"""第 ② 步：WebSocket 可观测性与异常路径测试。

全部用 fake/mock（无真实网络、无真实长连接）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import hardsub.server.ws as ws_mod
from hardsub.server.app import create_app
from hardsub.server.jobs import Job, JobManager
from hardsub.server.ws import Broadcaster, make_ws_router

REQUIRED_KEYS = {"connections", "sent", "dropped_overflow", "dropped_closed", "serialize_errors"}


# --------------------------------------------------------------------------- Broadcaster


def _connect(broadcaster: Broadcaster):
    async def _go():
        return await broadcaster.connect()

    return asyncio.run(_go())


def test_stats_has_required_counters() -> None:
    stats = Broadcaster().stats()
    assert REQUIRED_KEYS <= set(stats)


def test_overflow_counts_and_keeps_newest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ws_mod, "MAX_QUEUE", 2)
    b = Broadcaster()
    q = _connect(b)
    for i in range(4):
        b._fanout({"type": "progress", "n": i})
    stats = b.stats()
    assert stats["dropped_overflow"] == 2, "每次队列满应 +1 丢弃计数"
    # sent = 成功入队次数（含随后被挤掉的旧消息）；队列终态只保留最新 2 条
    assert stats["sent"] == 4
    assert q.qsize() == 2
    assert [q.get_nowait()["n"], q.get_nowait()["n"]] == [2, 3], "应保留最新两条"


def test_publish_loop_closed_counts(caplog: pytest.LogCaptureFixture) -> None:
    b = Broadcaster()
    loop = asyncio.new_event_loop()
    loop.close()
    b._loop = loop
    with caplog.at_level(logging.WARNING, logger="hardsub.server.ws"):
        b.publish({"type": "log", "line": "x"})
        b.publish({"type": "log", "line": "y"})
    assert b.stats()["dropped_closed"] == 2
    records = [r for r in caplog.records if r.name == "hardsub.server.ws"]
    assert len(records) == 1, "同类告警只记一次"
    assert "丢弃" in records[0].getMessage()


def test_publish_without_loop_counts() -> None:
    b = Broadcaster()
    b.publish({"type": "log"})
    assert b.stats()["dropped_closed"] == 1


def test_serialize_error_counts_and_skips(caplog: pytest.LogCaptureFixture) -> None:
    b = Broadcaster()
    q = _connect(b)
    with caplog.at_level(logging.WARNING, logger="hardsub.server.ws"):
        b.publish({"type": "log", "bad": object()})
    assert b.stats()["serialize_errors"] == 1
    assert b.stats()["sent"] == 0
    assert q.qsize() == 0
    records = [r for r in caplog.records if r.name == "hardsub.server.ws"]
    assert len(records) == 1 and "序列化失败" in records[0].getMessage()


def test_connection_counter() -> None:
    b = Broadcaster()
    q1 = _connect(b)
    q2 = _connect(b)
    assert b.stats()["connections"] == 2
    assert b.stats()["active"] == 2
    b.disconnect(q1)
    assert b.stats()["active"] == 1
    b.disconnect(q2)


# --------------------------------------------------------------------------- WS snapshot


def test_snapshot_error_is_reported_and_connection_survives() -> None:
    b = Broadcaster()

    def _boom():
        raise RuntimeError("snapshot boom")

    app = FastAPI()
    app.include_router(make_ws_router(b, _boom))
    client = TestClient(app)
    with client.websocket_connect("/ws/progress") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot"
        assert snap["jobs"] == []
        assert "snapshot boom" in snap["error"]

        # 连接保持：还能继续收到广播
        b.publish({"type": "log", "job_id": "j1", "line": "still alive"})
        got = ws.receive_json()
        assert got["type"] == "log" and got["line"] == "still alive"


def test_snapshot_ok_shape_unchanged() -> None:
    b = Broadcaster()
    app = FastAPI()
    app.include_router(make_ws_router(b, lambda: [{"job_id": "j1"}]))
    client = TestClient(app)
    with client.websocket_connect("/ws/progress") as ws:
        snap = ws.receive_json()
        assert snap == {"type": "snapshot", "jobs": [{"job_id": "j1"}]}


# --------------------------------------------------------------------------- _emit


def test_emit_exception_logged_once_with_traceback(caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    mgr = JobManager(runs_root=tmp_path, argv_builder=lambda job: ["noop"])
    try:
        def _sink(job, event):
            raise ValueError("sink exploded")

        mgr.set_event_sink(_sink)
        job = Job(job_id="j1", video_path="v.mp4", run_dir=tmp_path / "run")
        with caplog.at_level(logging.ERROR, logger="hardsub.server.jobs"):
            mgr._emit(job, "log", "a")
            mgr._emit(job, "log", "b")
        records = [r for r in caplog.records if r.name == "hardsub.server.jobs"]
        assert len(records) == 1, "同类错误只记一次"
        assert "sink exploded" in records[0].getMessage()
        assert records[0].exc_info is not None, "首次必须保留完整堆栈"
    finally:
        mgr.shutdown()


def test_emit_different_errors_both_logged(caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    mgr = JobManager(runs_root=tmp_path, argv_builder=lambda job: ["noop"])
    try:
        calls = {"n": 0}

        def _sink(job, event):
            calls["n"] += 1
            raise ValueError("err-a" if calls["n"] == 1 else "err-b")

        mgr.set_event_sink(_sink)
        job = Job(job_id="j1", video_path="v.mp4", run_dir=tmp_path / "run")
        with caplog.at_level(logging.ERROR, logger="hardsub.server.jobs"):
            mgr._emit(job, "log", "a")
            mgr._emit(job, "log", "b")
        records = [r for r in caplog.records if r.name == "hardsub.server.jobs"]
        assert len(records) == 2
    finally:
        mgr.shutdown()


# --------------------------------------------------------------------------- /health


def test_health_includes_ws_stats(tmp_path: Path) -> None:
    app = create_app(runs_root=tmp_path, probe=False)
    client = TestClient(app)
    body = client.get("/health").json()
    assert "ws" in body
    assert REQUIRED_KEYS <= set(body["ws"])
    assert all(isinstance(v, int) for v in body["ws"].values())
    # 既有字段不变
    assert body["ok"] is True
    assert body["version"]


def test_health_ws_reflects_drops(tmp_path: Path) -> None:
    app = create_app(runs_root=tmp_path, probe=False)
    client = TestClient(app)
    broadcaster = app.state.broadcaster
    broadcaster.publish({"type": "log"})  # 无 loop → dropped_closed
    body = client.get("/health").json()
    assert body["ws"]["dropped_closed"] >= 1


# --------------------------------------------------------------------------- api_client 修复


def test_build_run_body_payload() -> None:
    from hardsub.ui.desktop.api_client import build_run_body

    body = build_run_body("a.mp4", ["burnin.mode=inpaint"], "openai", "gpt-4o-mini")
    assert body == {
        "video_path": "a.mp4",
        "overrides": ["burnin.mode=inpaint"],
        "translate_engine": "openai",
        "ollama_model": "gpt-4o-mini",
    }
    assert json.dumps(body)  # 可序列化


def test_submit_passes_engine_fields_into_body() -> None:
    """回归：_submit 曾引用未传入的 translate_engine（NameError 被吞成'提交失败'）。"""
    from hardsub.ui.desktop.api_client import BackendClient

    client = BackendClient("http://127.0.0.1:1")
    captured = []
    client._spawn = lambda coro: captured.append(coro)  # type: ignore[method-assign]
    client.submit("a.mp4", overrides=["x=1"], translate_engine="openai", ollama_model="gpt-4o-mini")
    assert len(captured) == 1
    body = captured[0].cr_frame.f_locals["body"]  # type: ignore[union-attr]
    assert body["translate_engine"] == "openai"
    assert body["ollama_model"] == "gpt-4o-mini"
    captured[0].close()
