"""用户级配置（翻译引擎 / API Key 等），落在 settings.json。

与 `appdirs.settings_file()` 同一个文件，只新增 `translate` 段；
读取时保留 `data_dir` 等已有字段，避免互相覆盖。

**Key 只以密文形式存在**（`secrets.encrypt`），且只有 `translate_api_key()`
会在进程内解密，接口层一律用 `masked_api_key()`。
"""

from __future__ import annotations

import json
from pathlib import Path

from . import secrets
from .appdirs import settings_file

DEFAULT_TRANSLATE: dict = {
    "engine": "ollama",           # ollama | openai
    "ollama_model": "",           # 空 = 用配置默认模型
    "api_base": "https://api.openai.com/v1",
    "model": "gpt-4o-mini",
    "api_key_enc": "",
    "usd_cny": 7.2,
}


def _read_all() -> dict:
    path = settings_file()
    if not path.is_file():
        return {}
    try:
        # utf-8-sig：兼容被记事本写过 BOM 的文件
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _translate_section(data: dict) -> dict:
    """settings.json 里的 translate 段必须是对象；坏数据类型一律当作没有。"""
    section = data.get("translate")
    return section if isinstance(section, dict) else {}


def _text(value: object, default: str = "") -> str:
    return value.strip() if isinstance(value, str) else default


def _write_all(data: dict) -> None:
    path = settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def get_translate() -> dict:
    """返回可直接下发给前端的配置：**不含明文 Key**。"""
    raw = {**DEFAULT_TRANSLATE, **_translate_section(_read_all())}
    key_enc = raw.get("api_key_enc") if isinstance(raw.get("api_key_enc"), str) else ""
    plain = secrets.decrypt(key_enc)
    return {
        "engine": raw["engine"] if raw.get("engine") in ("ollama", "openai") else "ollama",
        "ollama_model": _text(raw.get("ollama_model")),
        "api_base": _text(raw.get("api_base")) or DEFAULT_TRANSLATE["api_base"],
        "model": _text(raw.get("model")) or DEFAULT_TRANSLATE["model"],
        "has_key": bool(plain),
        "api_key_masked": secrets.mask(plain) if plain else "",
        "secure_storage": secrets.is_encrypted_storage(),
        "usd_cny": float(raw.get("usd_cny") or 7.2),
    }


def save_translate(patch: dict) -> dict:
    """保存配置。

    ``api_key`` 语义：
    - 不传 / ``None``      → 保持不变
    - ``""``              → 保持不变（输入框留空 = 不改）
    - ``"__clear__"``     → 删除已保存的 Key
    - 其它非空字符串       → 加密后覆盖
    """
    all_data = _read_all()
    current = {**DEFAULT_TRANSLATE, **_translate_section(all_data)}

    for field in ("engine", "ollama_model", "api_base", "model"):
        if field in patch and patch[field] is not None:
            current[field] = str(patch[field]).strip()

    if current["engine"] not in ("ollama", "openai"):
        current["engine"] = "ollama"

    key = patch.get("api_key")
    if key == "__clear__":
        current["api_key_enc"] = ""
    elif isinstance(key, str) and key.strip():
        current["api_key_enc"] = secrets.encrypt(key.strip())

    all_data["translate"] = current
    _write_all(all_data)
    return get_translate()


# --------------------------------------------------------------------------- 内部使用


def translate_api_key() -> str:
    """**仅供后端发起请求时使用**，绝不可出现在任何 HTTP 响应里。"""
    raw = {**DEFAULT_TRANSLATE, **_translate_section(_read_all())}
    return secrets.decrypt(raw.get("api_key_enc") if isinstance(raw.get("api_key_enc"), str) else "")


def engine() -> str:
    value = {**DEFAULT_TRANSLATE, **_translate_section(_read_all())}.get("engine")
    return value if value in ("ollama", "openai") else "ollama"


def ollama_model() -> str:
    return _text({**DEFAULT_TRANSLATE, **_translate_section(_read_all())}.get("ollama_model"))


def api_base() -> str:
    return _text({**DEFAULT_TRANSLATE, **_translate_section(_read_all())}.get("api_base"))


def api_model() -> str:
    return _text({**DEFAULT_TRANSLATE, **_translate_section(_read_all())}.get("model"))


def usd_cny() -> float:
    try:
        return float({**DEFAULT_TRANSLATE, **_translate_section(_read_all())}.get("usd_cny") or 7.2)
    except (TypeError, ValueError):
        return 7.2


def settings_path() -> Path:
    return settings_file()
