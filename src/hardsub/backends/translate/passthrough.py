"""不翻译后端：原样输出。

存在的意义：M4 联调、以及"翻译服务不可用时不让流水线断"。
**必须在 QC 里打 flag**，否则会产出"字幕还是中文"的成片而无人察觉。
"""

from __future__ import annotations

from dataclasses import dataclass

from .base import TranslateItem


@dataclass
class PassthroughBackend:
    name = "passthrough"

    def available(self) -> tuple[bool, str]:
        return True, "passthrough（不翻译，仅联调）"

    def translate(self, items: list[TranslateItem], *, context: list[str] | None = None) -> list[str]:
        return [it.text for it in items]

    def close(self) -> None:
        return None
