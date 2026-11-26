"""显存/模型调度：阶段级驻留 + 显式卸载。

背景（本机 8 GB 显存）：
- Ollama 跑 LLM 时会**常驻显存**（默认 5 分钟才释放）；
- M5 的 LaMa/torch 需要 1.2~2.5 GB；若 Ollama 不卸载，叠加 OCR(ONNX)+ASR 极易 OOM。

策略：
1. **同一时刻只允许一个"重"模型占用显存**（sequential 模式，默认）；
2. 阶段结束时**显式卸载**：Ollama 用 `keep_alive: 0` 打一发空请求；
3. 估算超预算时按 LRU 卸载，而不是等 OOM；
4. `resident` 模式只给 ≥16 GB 显存的机器用。

这里的 broker 只做"记账 + 触发卸载"，不亲自加载模型——
加载逻辑在各后端里，卸载逻辑用回调注入，便于单测（不需要真 GPU）。
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

# 各模型的显存占用估计（MB），M5 实测后回填
VRAM_TABLE: dict[str, int] = {
    "ollama:qwen2.5:3b-instruct": 2400,
    "ollama:qwen2.5:7b-instruct": 5200,
    "ocr:rapidocr": 0,          # ONNX CPU，不占显存
    "asr:faster-whisper-small": 0,  # CTranslate2 CPU
    "inpaint:lama": 1500,
    "inpaint:sttn": 2500,
    "inpaint:propainter": 6200,  # 8 GB 卡基本放不下
}


@dataclass
class ModelSlot:
    name: str
    vram_mb: int
    unload: Callable[[], None] | None = None
    loaded: bool = False
    last_used: float = 0.0

    def do_unload(self) -> None:
        if not self.loaded:
            return
        if self.unload is not None:
            try:
                self.unload()
            except Exception:  # noqa: BLE001 - 卸载失败不应阻断流水线
                pass
        self.loaded = False


class ResourceBroker:
    """极简显存记账器。"""

    def __init__(self, budget_mb: int, *, log: Callable[[str], None] | None = None) -> None:
        self.budget_mb = max(0, budget_mb)
        self._slots: dict[str, ModelSlot] = {}
        self._seq = 0
        self.log = log or (lambda m: None)

    def register(self, name: str, vram_mb: int, unload: Callable[[], None] | None = None) -> ModelSlot:
        slot = ModelSlot(name=name, vram_mb=max(0, vram_mb), unload=unload)
        self._slots[name] = slot
        return slot

    @property
    def used_mb(self) -> int:
        return sum(s.vram_mb for s in self._slots.values() if s.loaded)

    def acquire(self, name: str) -> bool:
        """确保 name 能装下：必要时按 LRU 卸载其它已加载模型。"""
        slot = self._slots.get(name)
        if slot is None:
            return False
        others = [s for n, s in self._slots.items() if n != name and s.loaded]
        while self.used_mb + slot.vram_mb > self.budget_mb and others:
            victim = min(others, key=lambda s: s.last_used)
            self.log(f"显存预算 {self.budget_mb}MB 不足，卸载 {victim.name}")
            victim.do_unload()
            others.remove(victim)
        if self.used_mb + slot.vram_mb > self.budget_mb:
            return False
        self._seq += 1
        slot.loaded = True
        slot.last_used = float(self._seq)
        return True

    def release(self, name: str) -> None:
        slot = self._slots.get(name)
        if slot is not None:
            slot.do_unload()

    def release_all(self) -> None:
        for s in self._slots.values():
            s.do_unload()

    def snapshot(self) -> dict[str, object]:
        return {
            "budget_mb": self.budget_mb,
            "used_mb": self.used_mb,
            "loaded": sorted(n for n, s in self._slots.items() if s.loaded),
        }


def ollama_release(endpoint: str = "http://127.0.0.1:11434", model: str = "", *, timeout: int = 10) -> bool:
    """让 Ollama 立刻卸载模型、释放显存（`keep_alive: 0` 的空生成请求）。

    在 M5 起擦除前调用；失败不抛（Ollama 可能压根没跑）。
    """
    if not model:
        return False
    url = endpoint.rstrip("/") + "/api/generate"
    body = json.dumps({"model": model, "prompt": "", "keep_alive": 0}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read(64)
        return True
    except Exception:  # noqa: BLE001
        return False
