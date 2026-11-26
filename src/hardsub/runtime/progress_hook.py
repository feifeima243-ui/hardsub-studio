"""阶段内进度上报：往日志里打 ``PROGRESS: n/N``，供服务端解析成百分比。

为什么要节流：擦除阶段 962 帧，如果每帧打一行，stdout 会被日志淹没，
WebSocket 和前端渲染都扛不住。这里按**百分比跨桶**触发（默认每 5% 一条），
962 帧 → 20 条日志，完全够用。
"""

from __future__ import annotations

from typing import Callable


class ProgressReporter:
    def __init__(
        self,
        log: Callable[[str], None],
        total: int,
        *,
        step: float = 0.05,
        label: str = "PROGRESS",
    ) -> None:
        self._log = log
        self._total = max(1, int(total))
        self._step = max(0.0, min(1.0, step))
        self._label = label
        self._next_bucket = self._step
        self._done = 0
        self.enabled = self._step > 0

    def update(self, done: int | None = None) -> None:
        """``done`` 缺省表示 +1；给了就按绝对值算。"""
        self._done = done if done is not None else self._done + 1
        if not self.enabled:
            return
        pct = min(1.0, self._done / self._total)
        while pct + 1e-9 >= self._next_bucket:
            self._emit()
            self._next_bucket += self._step

    def close(self) -> None:
        """收尾：保证出现过 100% 的那一条。"""
        if self.enabled and self._done > 0:
            self._emit()
            self._next_bucket = 2.0

    def _emit(self) -> None:
        done = min(self._done, self._total)
        self._log(f"{self._label}: {done}/{self._total}")
