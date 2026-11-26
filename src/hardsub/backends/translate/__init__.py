"""翻译后端层（M4）。"""

from .base import (
    PROMPT_VERSION,
    TranslateBackend,
    TranslateItem,
    TranslateResult,
    TranslationCache,
    chunk_items,
    clamp_translation,
    context_for,
    glossary_hash,
    tidy_spacing,
)
from .prompt import SYSTEM_PROMPT, build_glossary_block, build_user_prompt, parse_numbered_reply

__all__ = [
    "PROMPT_VERSION",
    "TranslateBackend",
    "TranslateItem",
    "TranslateResult",
    "TranslationCache",
    "chunk_items",
    "clamp_translation",
    "context_for",
    "glossary_hash",
    "tidy_spacing",
    "SYSTEM_PROMPT",
    "build_glossary_block",
    "build_user_prompt",
    "parse_numbered_reply",
]
