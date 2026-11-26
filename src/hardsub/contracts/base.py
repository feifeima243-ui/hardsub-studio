"""基础模型：全项目共用 pydantic 配置。

约定：
- 所有结构体 ``extra="forbid"``：配置/产物里的未知字段一律报错，防止拼写错误静默生效。
- 只有"落盘的顶层容器"才带 ``schema_version``；嵌套的小结构体不带，避免噪音。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

SCHEMA_VERSION = 1
"""产物 schema 版本。任何破坏兼容的字段变更必须 +1，并在 contracts/schema.py 里写迁移。"""


class HsrModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        validate_assignment=True,
        str_strip_whitespace=False,
        ser_json_timedelta="float",
    )


class Versioned(HsrModel):
    """需要落盘的顶层容器基类。"""

    schema_version: int = SCHEMA_VERSION


def canonical_json(obj: Any) -> str:
    """稳定序列化：用于内容哈希。禁止依赖 dict 顺序/浮点尾差。"""
    import json

    if isinstance(obj, BaseModel):
        obj = obj.model_dump(mode="json")
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
