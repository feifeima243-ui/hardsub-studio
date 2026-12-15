"""后端客户端：把 httpx / websockets 关在一个后台 asyncio 线程里。

**绝不跨线程碰 UI**：所有结果都通过 Qt 信号抛回主线程，
信号跨线程默认是 QueuedConnection，Qt 会把它排进主线程事件循环。

线程模型：
    GUI 主线程 ──submit()──▶ run_coroutine_threadsafe ──▶ asyncio 线程
    GUI 主线程 ◀──Signal.emit（自动排队）──────────────  asyncio 线程
"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any

import httpx
from PySide6.QtCore import QObject, Signal


def build_run_body(
    video_path: str,
    overrides: list[str] | None = None,
    translate_engine: str | None = None,
    ollama_model: str | None = None,
) -> dict:
    """构造 POST /run 的请求体（纯函数，便于单测）。"""
    return {
        "video_path": video_path,
        "overrides": list(overrides or []),
        "translate_engine": translate_engine,
        "ollama_model": ollama_model,
    }


class BackendClient(QObject):
    # 任意 WS 消息（snapshot/job/stage/progress/log）
    event = Signal(dict)
    # 连上/断开
    connection = Signal(bool)
    # POST /run 的返回
    submitted = Signal(dict)
    # 出错了（网络、后端 4xx/5xx）
    failed = Signal(str)
    # 连通性测试结果：(ok, 说明)
    probed = Signal(bool, str)
    # 通用 GET 的内部通道：(status, payload, callback)
    # 回调绝不能在 asyncio 线程执行，必须先经信号排队回主线程
    _fetched = Signal(object)

    def __init__(self, api_base: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.api_base = api_base.rstrip("/")
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._fetched.connect(self._deliver_fetched)

    # ------------------------------------------------------------------ 生命周期

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run_loop, name="hsr-api", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(lambda: None)
        if self._thread is not None:
            self._thread.join(timeout=3)

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        self._ready.set()
        try:
            loop.run_until_complete(self._ws_forever())
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                loop.close()

    # ------------------------------------------------------------------ WebSocket

    async def _ws_forever(self) -> None:
        import websockets

        while not self._stop.is_set():
            # 每轮重算：允许运行中改后端地址
            url = self.api_base.replace("http://", "ws://").replace("https://", "wss://") + "/ws/progress"
            try:
                async with websockets.connect(url, open_timeout=5, ping_interval=20) as ws:
                    self.connection.emit(True)
                    async for raw in ws:
                        if self._stop.is_set():
                            return
                        try:
                            message = json.loads(raw)
                        except (json.JSONDecodeError, TypeError):
                            continue
                        # 只把对象交给 UI：数组/字符串等畸形消息直接跳过，避免跨线程槽函数抛错
                        if isinstance(message, dict):
                            self.event.emit(message)
            except Exception:  # noqa: BLE001 - 断线重连交给循环
                self.connection.emit(False)
                await asyncio.sleep(2.0)

    # ------------------------------------------------------------------ 请求

    def submit(
        self,
        video_path: str,
        *,
        overrides: list[str] | None = None,
        translate_engine: str | None = None,
        ollama_model: str | None = None,
    ) -> None:
        body = build_run_body(video_path, overrides, translate_engine, ollama_model)
        self._spawn(self._submit(body))

    async def _submit(self, body: dict) -> None:
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                resp = await client.post(f"{self.api_base}/run", json=body)
            if resp.status_code >= 400:
                self.failed.emit(f"提交失败 {resp.status_code}: {resp.text[:200]}")
                return
            self.submitted.emit(resp.json())
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"提交失败：{exc}")

    def cancel(self, job_id: str) -> None:
        self._spawn(self._cancel(job_id))

    async def _cancel(self, job_id: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                await client.post(f"{self.api_base}/cancel/{job_id}")
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"取消失败：{exc}")

    def probe(self, base: str) -> None:
        """测试某个后端地址是否可用；成功则切换过去。"""
        self._spawn(self._probe(base.rstrip("/")))

    async def _probe(self, base: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{base}/health")
            if resp.status_code == 200:
                self.api_base = base
                self.probed.emit(True, f"连接成功 · {resp.json().get('version', '')}")
            else:
                self.probed.emit(False, f"HTTP {resp.status_code}")
        except Exception as exc:  # noqa: BLE001
            self.probed.emit(False, f"{type(exc).__name__}: {exc}")

    def fetch(self, path: str, on_done) -> None:
        """通用 GET。

        `on_done` 由 `_fetched` 信号在主线程执行——直接在工作线程调回调会让
        widget 的 setText()/setItem() 变成跨线程操作（Qt 会报
        "Cannot create children for a parent that is in a different thread" 并可能崩溃）。
        """

        async def _get() -> None:
            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    resp = await client.get(f"{self.api_base}{path}")
                self._fetched.emit(
                    (resp.status_code, resp.json() if resp.content else None, on_done)
                )
            except Exception as exc:  # noqa: BLE001
                self.failed.emit(f"请求 {path} 失败：{exc}")

        self._spawn(_get())

    def post(self, path: str, on_done, payload: dict | None = None) -> None:
        """POST（可选 JSON body），回调同样经信号回主线程。"""

        async def _post() -> None:
            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    resp = await client.post(f"{self.api_base}{path}", json=payload)
                self._fetched.emit(
                    (resp.status_code, resp.json() if resp.content else None, on_done)
                )
            except Exception as exc:  # noqa: BLE001
                self.failed.emit(f"请求 {path} 失败：{exc}")

        self._spawn(_post())

    def post_json(self, path: str, body: dict, on_done) -> None:
        """显式的 JSON POST（语义更清楚的别名）。"""
        self.post(path, on_done, payload=body)

    def _deliver_fetched(self, payload: object) -> None:
        """在主线程执行回调。"""
        status, data, callback = payload  # type: ignore[misc]
        if callback is not None:
            callback(status, data)

    def _spawn(self, coro: Any) -> None:
        if not self._ready.wait(timeout=5) or self._loop is None:
            self.failed.emit("后端客户端尚未就绪")
            return
        asyncio.run_coroutine_threadsafe(coro, self._loop)
