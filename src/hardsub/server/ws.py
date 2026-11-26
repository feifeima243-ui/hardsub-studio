"""WebSocket 广播：把任务事件实时推给 GUI（P1.3）。

线程模型：`publish()` 在工作线程里被调用，订阅者队列属于事件循环线程，
所以统一用 ``loop.call_soon_threadsafe`` 过桥，绝不直接 ``put_nowait``。

背压策略：每个连接的队列有上限，满了就丢**最旧**的消息——
进度类消息本来就是"最新的一条才有意义"，丢弃旧消息比阻塞流水线更合理。
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

MAX_QUEUE = 256


class Broadcaster:
    def __init__(self) -> None:
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    async def connect(self) -> asyncio.Queue[dict[str, Any]]:
        self._loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=MAX_QUEUE)
        with self._lock:
            self._subs.add(queue)
        return queue

    def disconnect(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subs.discard(queue)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)

    def publish(self, message: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._fanout, message)
        except RuntimeError:
            pass

    def _fanout(self, message: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._subs)
        for queue in targets:
            if queue.full():
                try:
                    queue.get_nowait()  # 丢最旧
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass


def make_ws_router(broadcaster: Broadcaster, snapshot_provider) -> APIRouter:
    router = APIRouter()

    @router.websocket("/ws/progress")
    async def progress_ws(ws: WebSocket) -> None:
        await ws.accept()
        queue = await broadcaster.connect()
        try:
            # 连上先给一份快照，GUI 不必再补一次 REST 调用
            await ws.send_json({"type": "snapshot", "jobs": snapshot_provider()})
            while True:
                message = await queue.get()
                await ws.send_json(message)
        except WebSocketDisconnect:
            pass
        except RuntimeError:
            pass
        finally:
            broadcaster.disconnect(queue)

    return router
