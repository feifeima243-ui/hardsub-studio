"""翻译后端注册表：按配置选择、按 fallback_chain 降级。"""

from __future__ import annotations

from pathlib import Path

import yaml

from ...config import TranslateCfg
from ...errors import HsrError
from .argos import ArgosBackend, ArgosUnavailable
from .base import TranslateBackend, TranslateItem
from .ollama import OllamaBackend
from .openai_compat import OpenAICompatBackend, OpenAICompatError
from .passthrough import PassthroughBackend


class TranslateUnavailable(HsrError):
    exit_code = 11


def load_glossary(path: str | Path) -> dict[str, str]:
    p = Path(path)
    if not p.exists():
        return {}
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    terms = data.get("terms", data)
    if not isinstance(terms, dict):
        return {}
    return {str(k): str(v) for k, v in terms.items()}


def build_translate(cfg: TranslateCfg, *, glossary: dict[str, str] | None = None) -> TranslateBackend:
    if cfg.backend == "ollama":
        return OllamaBackend(
            cfg=cfg.ollama,
            target_lang=cfg.target_lang,
            timeout_s=cfg.timeout_s,
            max_chars=cfg.max_chars_per_line or None,
            glossary=glossary,
        )
    if cfg.backend == "openai_compat":
        return OpenAICompatBackend(
            cfg=cfg.openai_compat,
            target_lang=cfg.target_lang,
            timeout_s=cfg.timeout_s,
            max_chars=cfg.max_chars_per_line or None,
            glossary=glossary,
        )
    if cfg.backend == "argos":
        return ArgosBackend(
            from_code=cfg.source_lang, to_code=cfg.target_lang,
            max_chars=cfg.max_chars_per_line or None,
        )
    if cfg.backend == "passthrough":
        return PassthroughBackend()
    raise TranslateUnavailable(
        f"翻译后端 {cfg.backend!r} 尚未实现。M4 已实现: ollama, argos, passthrough；"
        "已实现: ollama / openai_compat / argos / passthrough。"
    )


def build_chain(cfg: TranslateCfg, *, glossary: dict[str, str] | None = None) -> list[TranslateBackend]:
    """按 fallback_chain 构造成本最低的可用链；第一个是首选。"""
    out: list[TranslateBackend] = []
    for name in cfg.fallback_chain or [cfg.backend]:
        try:
            out.append(build_translate(cfg.model_copy(update={"backend": name}), glossary=glossary))
        except HsrError:
            continue
    if not out:
        raise TranslateUnavailable(f"fallback_chain 里没有可用后端: {cfg.fallback_chain}")
    return out


__all__ = [
    "OpenAICompatBackend",
    "TranslateBackend",
    "TranslateItem",
    "TranslateUnavailable",
    "build_translate",
    "build_chain",
    "load_glossary",
]
