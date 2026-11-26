"""显存调度与卸载的单测（纯记账，不需要 GPU）。"""

from __future__ import annotations

import pytest

from hardsub.runtime.resource import ResourceBroker, ollama_release


def test_acquire_within_budget() -> None:
    b = ResourceBroker(8000)
    b.register("a", 2000)
    assert b.acquire("a") is True
    assert b.used_mb == 2000


def test_acquire_unknown_slot() -> None:
    assert ResourceBroker(8000).acquire("nope") is False


def test_lru_eviction_happens() -> None:
    b = ResourceBroker(3000)
    unloaded: list[str] = []
    b.register("a", 2000, unload=lambda: unloaded.append("a"))
    b.register("b", 2000, unload=lambda: unloaded.append("b"))
    assert b.acquire("a") is True
    assert b.acquire("b") is True, "应卸载 a 腾位置"
    assert unloaded == ["a"]
    assert b.used_mb == 2000


def test_acquire_fails_when_single_model_too_big() -> None:
    b = ResourceBroker(1000)
    b.register("big", 2000)
    assert b.acquire("big") is False
    assert b.used_mb == 0


def test_release_calls_unload_once() -> None:
    b = ResourceBroker(8000)
    calls: list[int] = []
    b.register("a", 1000, unload=lambda: calls.append(1))
    b.acquire("a")
    b.release("a")
    b.release("a")
    assert calls == [1]
    assert b.used_mb == 0


def test_release_all() -> None:
    b = ResourceBroker(8000)
    got: list[str] = []
    b.register("a", 1000, unload=lambda: got.append("a"))
    b.register("b", 1000, unload=lambda: got.append("b"))
    b.acquire("a")
    b.acquire("b")
    b.release_all()
    assert sorted(got) == ["a", "b"]
    assert b.used_mb == 0


def test_unload_failure_does_not_raise() -> None:
    def boom():
        raise RuntimeError("cuda error")

    b = ResourceBroker(8000)
    b.register("a", 1000, unload=boom)
    b.acquire("a")
    b.release("a")  # 不应抛
    assert b.used_mb == 0


def test_snapshot_shape() -> None:
    b = ResourceBroker(4096)
    b.register("a", 1024)
    b.acquire("a")
    snap = b.snapshot()
    assert snap["budget_mb"] == 4096
    assert snap["loaded"] == ["a"]


def test_ollama_release_without_model_returns_false() -> None:
    assert ollama_release("http://127.0.0.1:1", "") is False


def test_ollama_release_swallows_network_error() -> None:
    # 端口 1 必然连不上；函数必须返回 False 而不是抛异常
    assert ollama_release("http://127.0.0.1:1", "qwen2.5:3b-instruct", timeout=1) is False
