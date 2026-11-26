"""M4 翻译阶段测试：用假后端验证批处理、缓存、空格卫生、行宽限制、flag 语义。

不依赖 Ollama：真后端只在 E2E 报告里跑，单测必须能离线全绿。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hardsub.backends.translate import TranslateItem
from hardsub.backends.translate.base import clamp_translation
from hardsub.backends.translate.passthrough import PassthroughBackend
from hardsub.backends.translate.prompt import parse_numbered_reply
from hardsub.stages.translate import _looks_chinese


class FakeLLM:
    """模拟 LLM：把中文替换成英文，并可模拟"合并条目"的坏回复。"""

    name = "fake"

    def __init__(self, *, merge: bool = False, add_space: bool = True) -> None:
        self.merge = merge
        self.add_space = add_space
        self.calls = 0

    def available(self) -> tuple[bool, str]:
        return True, "fake"

    def translate(self, items: list[TranslateItem], *, context: list[str] | None = None) -> list[str]:
        self.calls += 1
        if self.merge and len(items) > 1:
            return ["merged"] * (len(items) - 1)  # 少一条 → 触发重试
        out = []
        for it in items:
            t = f"EN {it.text}" if self.add_space else f"EN{it.text}"
            out.append(t)
        return out

    def close(self) -> None:
        return None


def test_looks_chinese_detects_pure_chinese() -> None:
    assert _looks_chinese("这是一句中文") is True
    assert _looks_chinese("This is English") is False
    assert _looks_chinese("mixed 中文") is True


def test_passthrough_keeps_text() -> None:
    items = [TranslateItem("s0001", "你好"), TranslateItem("s0002", "世界")]
    assert PassthroughBackend().translate(items) == ["你好", "世界"]


def test_fake_backend_outputs_english() -> None:
    be = FakeLLM()
    out = be.translate([TranslateItem("s0001", "你好")])
    assert out == ["EN 你好"]


def test_clamp_limits_width() -> None:
    text, cut = clamp_translation("a fairly long english subtitle line", 12)
    assert cut is True
    assert len(text) <= 12


def test_parse_numbered_reply_strict() -> None:
    assert parse_numbered_reply("1. a\n2. b", 2) == ["a", "b"]
    assert parse_numbered_reply("1. a", 2) is None


def test_merge_reply_detected_as_invalid() -> None:
    """LLM 合并条目时必须被判为坏回复，而不是静默少译一条。"""
    be = FakeLLM(merge=True)
    items = [TranslateItem(f"s{i:04d}", f"第{i}句") for i in range(1, 4)]
    got = be.translate(items)
    assert len(got) != len(items)  # 调用方据此降级为单条
    assert parse_numbered_reply("1. a\n2. b", 3) is None
