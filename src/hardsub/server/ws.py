"""WebSocket 广播：把任务事件实时推给 GUI（P1.3）。

线程模型：`publish()` 在工作线程里被调用，订阅者队列属于事件循环线程，
所以统一用 ``loop.call_soon_threadsafe`` 过桥，绝不直接 ``put_nowait``。

背压策略：每个连接的队列有上限，满了就丢**最旧**的消息——
进度类消息本来就是"最新的一条才有意义"，丢弃旧消息比阻塞流水线更合理。

可观测性（v1.2）：
- 所有"丢弃/失败"路径都有计数器，可通过 ``/health`` 的 ``ws`` 字段查看；
- 告警日志按(类别)只打一次，**首次保留完整原因**，避免轮询刷屏；
- 任何异常都不再静默吞掉。
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)

MAX_QUEUE = 256


class Broadcaster:
    def __init__(self) -> None:
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        # 计数器（只增不减，便于排查；语义见 /health ws 字段）
        self._connections = 0
        self._sent = 0
        self._dropped_overflow = 0
        self._dropped_closed = 0
        self._serialize_errors = 0
        self._warned: set[str] = set()

    # ------------------------------------------------------------------ 订阅管理

    async def connect(self) -> asyncio.Queue[dict[str, Any]]:
        self._loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=MAX_QUEUE)
        with self._lock:
            self._subs.add(queue)
            self._connections += 1
        return queue

    def disconnect(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subs.discard(queue)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)

    # ------------------------------------------------------------------ 统计

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "connections": self._connections,
                "active": len(self._subs),
                "sent": self._sent,
                "dropped_overflow": self._dropped_overflow,
                "dropped_closed": self._dropped_closed,
                "serialize_errors": self._serialize_errors,
            }

    def _incr(self, field: str) -> None:
        with self._lock:
            setattr(self, f"_{field}", getattr(self, f"_{field}") + 1)

    def _warn_once(self, key: str, message: str, *args: Any, exc_info: bool = False) -> None:
        with self._lock:
            if key in self._warned:
                return
            self._warned.add(key)
        logger.warning(message, *args, exc_info=exc_info)

    # ------------------------------------------------------------------ 广播

    def publish(self, message: dict[str, Any]) -> None:
        # 先做一次严格序列化检查：坏消息不能进队列，否则每个连接都会在 send 时炸
        try:
            json.dumps(message, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            self._incr("serialize_errors")
            self._warn_once(
                f"serialize:{type(exc).__name__}",
                "WS 消息序列化失败，已丢弃（仅记录首次）：%s: %s；消息=%.200r",
                type(exc).__name__, exc, message,
            )
            return

        loop = self._loop
        if loop is None or loop.is_closed():
            self._incr("dropped_closed")
            self._warn_once(
                "closed",
                "WebSocket 事件循环未就绪/已关闭，消息被丢弃（仅记录首次，dropped_closed 持续计数）。"
                "常见原因：任务在服务启动前或关闭后仍在发事件。",
            )
            return
        try:
            loop.call_soon_threadsafe(self._fanout, message)
        except RuntimeError as exc:
            self._incr("dropped_closed")
            self._warn_once(
                "call_soon",
                "WebSocket 事件循环拒绝投递（可能刚关闭）：%s；消息类型=%r",
                exc, message.get("type"),
            )

    def _fanout(self, message: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._subs)
        for queue in targets:
            if queue.full():
                try:
                    queue.get_nowait()  # 丢最旧
                    self._incr("dropped_overflow")
                    self._warn_once(
                        "overflow",
                        "WebSocket 订阅队列已满（上限 %s），开始丢弃最旧消息（仅记录首次）。"
                        "说明消费端太慢：检查 GUI 是否卡住或断网未断开。",
                        MAX_QUEUE,
                    )
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(message)
                self._incr("sent")
            except asyncio.QueueFull:
                self._incr("dropped_overflow")
                self._warn_once(
                    "overflow",
                    "WebSocket 订阅队列已满（上限 %s），开始丢弃最旧消息（仅记录首次）。"
                    "说明消费端太慢：检查 GUI 是否卡住或断网未断开。",
                    MAX_QUEUE,
                )


def make_ws_router(broadcaster: Broadcaster, snapshot_provider, downloads_provider=None) -> APIRouter:
    router = APIRouter()

    @router.websocket("/ws/progress")
    async def progress_ws(ws: WebSocket) -> None:
        await ws.accept()
        queue = await broadcaster.connect()
        try:
            # 连上先给一份快照，GUI 不必再补一次 REST 调用。
            # 快照构造失败不能断连：发一个带 error 的快照，让前端显示降级状态。
            try:
                jobs = snapshot_provider()
                snapshot: dict[str, Any] = {
                    "type": "snapshot",
                    "jobs": jobs if isinstance(jobs, list) else [],
                }
            except Exception as exc:  # noqa: BLE001 - 快照失败不应中断连接
                logger.exception("构造 WS 快照失败，发送降级快照")
                snapshot = {
                    "type": "snapshot",
                    "jobs": [],
                    "error": f"{type(exc).__name__}: {exc}",
                }
            # 下载任务快照：只加字段，失败也不影响主快照/连接
            if downloads_provider is not None:
                try:
                    downloads = downloads_provider()
                    snapshot["downloads"] = downloads if isinstance(downloads, list) else []
                except Exception as exc:  # noqa: BLE001
                    logger.warning("构造下载快照失败：%s: %s", type(exc).__name__, exc)
                    snapshot["downloads"] = []
                    snapshot["downloads_error"] = f"{type(exc).__name__}: {exc}"
            await ws.send_json(snapshot)

            while True:
                message = await queue.get()
                await ws.send_json(message)
        except WebSocketDisconnect:
            pass
        except Exception as exc:  # noqa: BLE001 - 记录原因，不再静默
            logger.warning(
                "WebSocket 连接异常结束：%s: %s（broadcaster=%s）",
                type(exc).__name__, exc, broadcaster.stats(),
            )
        finally:
            broadcaster.disconnect(queue)

    return router
