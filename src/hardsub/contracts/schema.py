"""产物 schema 守卫。

规则（写进 docs/02-schema-policy.md，从 M1 起生效）：
1. 落盘产物带 `schema_version`；
2. 读取时版本不匹配 → **显式报错**，绝不"按新 schema 猜着解析旧数据"；
3. 报错信息必须给出可执行动作（`--force` 重跑该阶段）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from ..errors import HsrError
from .base import SCHEMA_VERSION

T = TypeVar("T", bound=BaseModel)


class SchemaMismatch(HsrError):
    exit_code = 7


def check_version(data: dict[str, Any], *, where: str = "", expected: int = SCHEMA_VERSION) -> None:
    got = data.get("schema_version")
    if got is None:
        raise SchemaMismatch(f"{where or '产物'} 缺少 schema_version 字段，无法确认兼容性")
    if int(got) != expected:
        raise SchemaMismatch(
            f"{where or '产物'} 的 schema_version={got}，当前程序需要 {expected}。\n"
            f"该版本没有迁移路径，请用 `hsr run --force` 或 `hsr stage run <stage> --force` 重跑。"
        )


def load_versioned(path: str | Path, model_cls: type[T], *, expected: int = SCHEMA_VERSION) -> T:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"产物不存在: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SchemaMismatch(f"{p.name} 顶层不是 JSON object")
    check_version(data, where=p.name, expected=expected)
    return model_cls.model_validate(data)
