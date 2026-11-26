"""翻译 prompt 生成（纸面设计的代码化，不含后端调用）。

M4 的三条硬约束（写进 prompt，也写在这里便于单测）：
1. **逐条对应**：输入 N 条，输出必须 N 条，不合并、不拆分、不增删；
2. **长度约束**：每条尽量不超过 max_chars（由 M6 字体度量回填）；
3. **空格卫生**：英文单词之间单空格，标点前不留空格，不出现连续空格。

术语表通过 ``glossary`` 注入，只影响用词，不影响条目结构。
"""

from __future__ import annotations

from .base import PROMPT_VERSION, TranslateItem

SYSTEM_PROMPT = (
    "You are a professional subtitle translator. Translate Simplified Chinese subtitles to English.\n"
    "HARD RULES:\n"
    "1. OUTPUT LANGUAGE IS ENGLISH ONLY. Never output Chinese characters. If the answer contains any Chinese, it is wrong.\n"
    "2. Input is a numbered list. Output MUST be a numbered list with the SAME number of items. Never merge or split.\n"
    "3. Output translations only: no explanation, no quotes, no pinyin, no romanization.\n"
    "4. Keep each line short and natural for subtitles; exactly one line each.\n"
    "5. Numbers, units and proper nouns follow the glossary.\n"
    "6. English punctuation: one space after punctuation, none before; never two consecutive spaces."
)


SYSTEM_PROMPT_ZH = (
    "You are a professional subtitle translator. Translate English subtitles into Simplified Chinese.\n"
    "HARD RULES:\n"
    "1. OUTPUT LANGUAGE IS SIMPLIFIED CHINESE ONLY. Never output English sentences.\n"
    "2. Input is a numbered list. Output MUST be a numbered list with the SAME number of items.\n"
    "3. Output translations only: no explanation, no quotes, no pinyin.\n"
    "4. Keep each line short and natural for subtitles; one line each.\n"
    "5. Use the glossary terms exactly when provided.\n"
    "6. Use Chinese punctuation (，。！？) and no space between Chinese characters."
)


def system_prompt_for(target_lang: str = "en") -> str:
    """按目标语言选 system prompt（目前支持英文/简体中文）。"""
    return SYSTEM_PROMPT_ZH if target_lang == "zh" else SYSTEM_PROMPT


def build_glossary_block(glossary: dict[str, str] | None) -> str:
    if not glossary:
        return ""
    lines = [
        "GLOSSARY (mandatory). Use these terms EXACTLY as given. "
        "Never substitute a different gemstone/material name on your own:"
    ]
    for k, v in sorted(glossary.items()):
        lines.append(f"- {k} → {v}")
    return "\n".join(lines)


def build_user_prompt(
    items: list[TranslateItem],
    *,
    context: list[str] | None = None,
    glossary: dict[str, str] | None = None,
    max_chars: int | None = None,
    target_lang: str = "en",
) -> str:
    """拼出用户侧 prompt。context 是前后文（只作参考，不要求翻译）。"""
    parts: list[str] = []
    gb = build_glossary_block(glossary)
    if gb:
        parts.append(gb)
    if context:
        parts.append("上文参考（不要翻译）：\n" + "\n".join(f"- {c}" for c in context))
    limit = ""
    if max_chars:
        limit = f" (max {max_chars} characters each)"
    body = "\n".join(f"{i}. {it.text}" for i, it in enumerate(items, 1))
    if target_lang == "zh":
        head = f"把下面 {len(items)} 条英文字幕翻译成简体中文{limit}，输出同样条数的编号列表："
    else:
        head = (
            f"Translate the following {len(items)} subtitle lines into ENGLISH{limit}, "
            f"and output exactly {len(items)} numbered lines:"
        )
    parts.append(f"{head}\n{body}")
    return "\n\n".join(parts)


def parse_numbered_reply(reply: str, expected: int) -> list[str] | None:
    """解析 "1. xxx" 形式的回复；条数不符返回 None（由调用方重试/回退）。"""
    lines = [ln.strip() for ln in (reply or "").splitlines() if ln.strip()]
    out: list[str] = []
    for ln in lines:
        # 支持 "1. " / "1) " / "1、" 
        for sep in (". ", ") ", "、", "."):
            idx = ln.find(sep)
            if idx > 0 and ln[:idx].strip().isdigit():
                out.append(ln[idx + len(sep) :].strip())
                break
    if len(out) != expected:
        return None
    return out


__all__ = [
    "PROMPT_VERSION",
    "SYSTEM_PROMPT",
    "SYSTEM_PROMPT_ZH",
    "system_prompt_for",
    "build_glossary_block",
    "build_user_prompt",
    "parse_numbered_reply",
]
