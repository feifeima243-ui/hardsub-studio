"""翻译后端协议与可复用组件（**不含任何具体后端实现**）。

M4 的设计立场：
- 阶段只认 ``TranslateBackend`` 协议，不认识 Ollama/Argos；
- 批处理、长度约束、缓存、重试这些**跨后端共性**放在本模块，后端只负责"把一批文本翻出来"；
- 缓存按内容哈希，命中率决定二次运行的成本（改一句不会重翻全片）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

PROMPT_VERSION = "v2"
"""v2: 3B 模型把"翻译成英文"执行成中文改写，改为英文硬约束 + 英文 user prompt。"""


@dataclass
class TranslateItem:
    segment_id: str
    text: str
    start: float = 0.0
    end: float = 0.0
    max_chars: int | None = None
    """该行允许的最大英文字符数（由 M6 的字体度量回填；M4 阶段可为 None）。"""
    note: str = ""


@dataclass
class TranslateResult:
    segment_id: str
    text: str
    cached: bool = False
    truncated: bool = False
    flags: list[str] = field(default_factory=list)


@runtime_checkable
class TranslateBackend(Protocol):
    name: str

    def available(self) -> tuple[bool, str]:
        """(可用?, 说明)。用于 fallback_chain 决策，不能抛异常。"""

    def translate(self, items: list[TranslateItem], *, context: list[str] | None = None) -> list[str]:
        """返回与 items 等长的译文列表；顺序必须一致。"""

    def close(self) -> None: ...


# --------------------------------------------------------------------------- 批处理


def chunk_items(items: list[TranslateItem], size: int) -> list[list[TranslateItem]]:
    """按固定条数切批。空输入返回空列表，不返回 [[]]。"""
    if size <= 0:
        raise ValueError("batch size 必须为正")
    return [items[i : i + size] for i in range(0, len(items), size)]


def context_for(items: list[TranslateItem], index: int, lines: int) -> list[str]:
    """取第 index 条前后各 lines 条原文，作为翻译上下文（提升代词/术语一致性）。"""
    if lines <= 0:
        return []
    lo = max(0, index - lines)
    hi = min(len(items), index + lines + 1)
    return [it.text for j, it in enumerate(items[lo:hi], start=lo) if j != index]


# --------------------------------------------------------------------------- 长度约束


def clamp_translation(text: str, max_chars: int | None) -> tuple[str, bool]:
    """把译文压到 max_chars 以内，尽量在词边界断开。

    返回 (文本, 是否被截断)。max_chars 为 None 或 <=0 时原样返回。
    """
    t = " ".join((text or "").split())
    if not max_chars or max_chars <= 0 or len(t) <= max_chars:
        return t, False

    cut = t[:max_chars]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    cut = cut.rstrip(" ,.;:!?-—")
    return cut, True


# --------------------------------------------------------------------------- 缓存


class TranslationCache:
    """内容寻址的译文缓存：key = 文本 + 语言对 + 模型 + prompt 版本 + 术语表哈希。

    设计成"读时惰性、写时整体落盘"，避免每条都做一次 IO。
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else None
        self._data: dict[str, str] = {}
        self.hits = 0
        self.misses = 0
        if self.path and self.path.exists():
            self._data = json.loads(self.path.read_text(encoding="utf-8"))

    @staticmethod
    def make_key(
        text: str,
        *,
        src: str,
        tgt: str,
        model: str,
        prompt_version: str = PROMPT_VERSION,
        glossary_hash: str = "",
        backend: str = "",
        endpoint: str = "",
    ) -> str:
        """backend/endpoint 必须进 key：否则 stub/Argos/不同服务器会串数据。

        （M4 踩过的真实 bug：本地 stub 服务器用同一个模型名跑出的文本被缓存成正式译文。）
        """
        payload = "|".join(
            [
                " ".join((text or "").split()),
                src,
                tgt,
                model,
                prompt_version,
                glossary_hash,
                backend,
                endpoint,
            ]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get(self, key: str) -> str | None:
        v = self._data.get(key)
        if v is None:
            self.misses += 1
        else:
            self.hits += 1
        return v

    def put(self, key: str, value: str) -> None:
        self._data[key] = value

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)

    def __len__(self) -> int:
        return len(self._data)

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return self.hits / total if total else 0.0


# --------------------------------------------------------------------------- Token 统计与成本


@dataclass
class TokenUsage:
    """一次（或累计）翻译的 token 消耗。"""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    requests: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def add(self, prompt: int | None, completion: int | None) -> None:
        self.prompt_tokens += int(prompt or 0)
        self.completion_tokens += int(completion or 0)
        self.requests += 1

    def to_dict(self) -> dict:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "requests": self.requests,
        }


# 每 100 万 token 的美元单价（input, output）。本地模型不计费。
# 数值为公开报价的近似值，仅用于给用户一个量级参考，不作为账单依据。
PRICING: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "qwen-max": (1.60, 6.40),
    "qwen-plus": (0.40, 1.20),
    "qwen-turbo": (0.05, 0.20),
    "deepseek-chat": (0.27, 1.10),
    "deepseek-reasoner": (0.55, 2.19),
}

USD_TO_CNY = 7.2


def estimate_cost(model: str, usage: TokenUsage, *, usd_cny: float = USD_TO_CNY) -> dict:
    """按模型名查表估算费用；查不到时返回 0 并标记 unknown。"""
    name = (model or "").lower()
    rates = next((r for key, r in PRICING.items() if key in name), None)
    if rates is None:
        return {
            "model": model,
            "known": False,
            "usd": 0.0,
            "cny": 0.0,
            "rate_usd_per_1m": None,
        }
    in_rate, out_rate = rates
    usd = usage.prompt_tokens / 1e6 * in_rate + usage.completion_tokens / 1e6 * out_rate
    return {
        "model": model,
        "known": True,
        "usd": round(usd, 6),
        "cny": round(usd * usd_cny, 4),
        "rate_usd_per_1m": {"input": in_rate, "output": out_rate},
    }


def glossary_hash(glossary: dict[str, str] | None) -> str:
    if not glossary:
        return ""
    blob = json.dumps(glossary, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------- 文本卫生


def tidy_spacing(text: str) -> str:
    """翻译输出的空格卫生：单空格、去首尾、标点前不留空格。

    规则（M4 评审确认）：英文里保留一个半角空格，绝不出现连续空格；
    中英混排（品牌名保留中文）时中英之间一个空格。
    """
    import re

    t = (text or "").strip()
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    t = re.sub(rf"([{r'一-龥'}])([A-Za-z0-9])", r"\1 \2", t)
    t = re.sub(rf"([A-Za-z0-9])([{r'一-龥'}])", r"\1 \2", t)
    return t.strip()
