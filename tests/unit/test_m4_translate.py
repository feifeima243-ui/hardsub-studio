"""M4 翻译骨架测试：批处理 / 长度截断 / 缓存命中 / prompt 结构 / mock 后端。

按评审要求：这一层只测"跨后端共性"，不测任何具体后端实现。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hardsub.backends.translate import (
    PROMPT_VERSION,
    TranslateBackend,
    TranslateItem,
    TranslationCache,
    chunk_items,
    clamp_translation,
    context_for,
    glossary_hash,
    tidy_spacing,
)
from hardsub.backends.translate.prompt import (
    SYSTEM_PROMPT,
    build_glossary_block,
    build_user_prompt,
    parse_numbered_reply,
)


class MockBackend:
    """最小可用后端：逐条加前缀，可按参数模拟"条数不符"的坏回复。"""

    name = "mock"

    def __init__(self, *, drop_one: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.drop_one = drop_one

    def available(self) -> tuple[bool, str]:
        return True, "mock"

    def translate(self, items: list[TranslateItem], *, context: list[str] | None = None) -> list[str]:
        self.calls.append([it.text for it in items])
        out = [f"EN({it.text})" for it in items]
        return out[:-1] if self.drop_one else out

    def close(self) -> None:
        return None


def _items(n: int) -> list[TranslateItem]:
    return [TranslateItem(segment_id=f"s{i:04d}", text=f"第{i}句") for i in range(1, n + 1)]


# --------------------------------------------------------------------------- 协议


def test_mock_backend_satisfies_protocol() -> None:
    assert isinstance(MockBackend(), TranslateBackend)


def test_backend_available_does_not_raise() -> None:
    ok, why = MockBackend().available()
    assert ok is True and why


def test_backend_detects_short_reply() -> None:
    be = MockBackend(drop_one=True)
    got = be.translate(_items(3))
    assert len(got) != 3, "坏后端返回条数不符，调用方应能检测"


# --------------------------------------------------------------------------- 批处理


def test_chunk_items_even_split() -> None:
    assert [len(c) for c in chunk_items(_items(10), 4)] == [4, 4, 2]


def test_chunk_items_empty_returns_empty() -> None:
    assert chunk_items([], 5) == []


def test_chunk_items_rejects_zero_size() -> None:
    with pytest.raises(ValueError):
        chunk_items(_items(3), 0)


def test_chunk_items_preserves_order() -> None:
    flat = [it.segment_id for batch in chunk_items(_items(7), 3) for it in batch]
    assert flat == [f"s{i:04d}" for i in range(1, 8)]


def test_context_window_excludes_self() -> None:
    items = _items(5)
    ctx = context_for(items, 2, 1)
    assert items[2].text not in ctx
    assert len(ctx) == 2


def test_context_window_zero_returns_empty() -> None:
    assert context_for(_items(5), 2, 0) == []


def test_context_window_clamped_at_edges() -> None:
    ctx = context_for(_items(3), 0, 2)
    assert len(ctx) == 2


# --------------------------------------------------------------------------- 长度截断


def test_clamp_noop_when_within_limit() -> None:
    text, cut = clamp_translation("short line", 20)
    assert (text, cut) == ("short line", False)


def test_clamp_cuts_on_word_boundary() -> None:
    text, cut = clamp_translation("this is a fairly long subtitle line", 15)
    assert cut is True
    assert text == "this is a"
    assert len(text) <= 15


def test_clamp_strips_trailing_punctuation() -> None:
    text, _ = clamp_translation("hello world, this is long", 13)
    assert not text.endswith(",")


def test_clamp_none_means_no_limit() -> None:
    text, cut = clamp_translation("whatever long text", None)
    assert cut is False
    assert text == "whatever long text"


def test_clamp_collapses_internal_spaces() -> None:
    text, _ = clamp_translation("a    b", 50)
    assert text == "a b"


# --------------------------------------------------------------------------- 缓存


def test_cache_hit_and_miss() -> None:
    c = TranslationCache()
    k = c.make_key("你好", src="zh", tgt="en", model="m")
    assert c.get(k) is None
    c.put(k, "hello")
    assert c.get(k) == "hello"
    assert c.hits == 1 and c.misses == 1


def test_cache_key_sensitive_to_model_and_prompt() -> None:
    base = TranslationCache.make_key("你好", src="zh", tgt="en", model="a")
    assert base != TranslationCache.make_key("你好", src="zh", tgt="en", model="b")
    assert base != TranslationCache.make_key("你好", src="zh", tgt="en", model="a", prompt_version="v3")
    assert base != TranslationCache.make_key("你好", src="zh", tgt="en", model="a", glossary_hash="x")


def test_cache_key_insensitive_to_whitespace() -> None:
    a = TranslationCache.make_key("你好 世界", src="zh", tgt="en", model="m")
    b = TranslationCache.make_key(" 你好   世界 ", src="zh", tgt="en", model="m")
    assert a == b


def test_cache_persists(tmp_path: Path) -> None:
    p = tmp_path / "cache.json"
    c = TranslationCache(p)
    k = c.make_key("你好", src="zh", tgt="en", model="m")
    c.put(k, "hello")
    c.save()

    c2 = TranslationCache(p)
    assert c2.get(k) == "hello"
    assert json.loads(p.read_text(encoding="utf-8"))


def test_glossary_hash_stable_and_sensitive() -> None:
    g1 = {"蓝宝石": "sapphire", "石榴石": "garnet"}
    g2 = {"石榴石": "garnet", "蓝宝石": "sapphire"}
    assert glossary_hash(g1) == glossary_hash(g2)
    assert glossary_hash(g1) != glossary_hash({"蓝宝石": "sapphire"})


# --------------------------------------------------------------------------- prompt


def test_system_prompt_has_key_constraints() -> None:
    for kw in ("SAME number of items", "no explanation", "two consecutive spaces"):
        assert kw in SYSTEM_PROMPT


def test_user_prompt_lists_items_with_numbers() -> None:
    p = build_user_prompt(_items(3), max_chars=20)
    assert "1. 第1句" in p
    assert "3. 第3句" in p
    assert "3 subtitle lines into ENGLISH" in p
    assert "20 characters" in p


def test_user_prompt_includes_glossary_and_context() -> None:
    p = build_user_prompt(_items(2), context=["上一句"], glossary={"蓝宝石": "sapphire"})
    assert "sapphire" in p
    assert "上文参考" in p or "Reference" in p


def test_parse_numbered_reply_ok() -> None:
    reply = "1. Sapphire\n2. Garnet\n3. Ring"
    assert parse_numbered_reply(reply, 3) == ["Sapphire", "Garnet", "Ring"]


def test_parse_numbered_reply_count_mismatch() -> None:
    assert parse_numbered_reply("1. Only one", 3) is None


def test_parse_numbered_reply_handles_cn_numbering() -> None:
    assert parse_numbered_reply("1、甲\n2、乙", 2) == ["甲", "乙"]


# --------------------------------------------------------------------------- 空格卫生


def test_tidy_spacing_collapses() -> None:
    assert tidy_spacing("hello   world") == "hello world"


def test_tidy_spacing_removes_space_before_punct() -> None:
    assert tidy_spacing("hello , world .") == "hello, world."


def test_tidy_spacing_keeps_single_space_between_latin_and_cjk() -> None:
    assert tidy_spacing("蓝宝石ring") == "蓝宝石 ring"
    assert tidy_spacing("ring蓝宝石") == "ring 蓝宝石"


def test_prompt_version_is_stable() -> None:
    assert PROMPT_VERSION == "v2"


def test_system_prompt_for_chinese_target() -> None:
    from hardsub.backends.translate.prompt import build_user_prompt, system_prompt_for
    from hardsub.backends.translate.base import TranslateItem

    assert "SIMPLIFIED CHINESE" in system_prompt_for("zh")
    assert "ENGLISH" in system_prompt_for("en")
    p = build_user_prompt([TranslateItem("s0001", "Hello there")], target_lang="zh")
    assert "简体中文" in p
    p2 = build_user_prompt([TranslateItem("s0001", "你好")], target_lang="en")
    assert "into ENGLISH" in p2


def test_untranslated_detection_is_direction_aware() -> None:
    from hardsub.stages.translate import _looks_untranslated

    assert _looks_untranslated("Hello world", "zh") is True
    assert _looks_untranslated("你好世界", "zh") is False
    assert _looks_untranslated("2024", "zh") is False
    assert _looks_untranslated("还残留中文", "en") is True
    assert _looks_untranslated("All English", "en") is False
