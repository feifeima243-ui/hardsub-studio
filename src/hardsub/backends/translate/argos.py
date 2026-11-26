"""Argos Translate 后端：完全离线的 NMT 兜底。

定位：**不是主力**。质量明显弱于本地 LLM，只用于
- Ollama 不可用时的降级；
- 无 GPU / 低配机器的可运行路径。

两个必须注意的工程点：
1. `pip install argostranslate` 会经 `stanza` 间接触发 **torch**（Windows 默认轮子约 2.5 GB，
   而且 CUDA 版本与本项目 M5 要用的 cu128 不一致）。所以本项目要求用 `--no-deps` 安装，
   见 `requirements/argos.in`。
2. Argos 的包索引默认走 raw.githubusercontent.com，在国内常不可达；
   `ensure_package()` 会把失败原因原样抛出来，不静默降级。
"""

from __future__ import annotations

from dataclasses import dataclass

from ...errors import HsrError
from .base import TranslateItem, clamp_translation, tidy_spacing


class ArgosUnavailable(HsrError):
    exit_code = 13


@dataclass
class ArgosBackend:
    from_code: str = "zh"
    to_code: str = "en"
    max_chars: int | None = None
    name = "argos"
    _ready: bool = False

    # ------------------------------------------------------------------ probe

    def _load(self):
        try:
            from argostranslate import package, translate  # noqa: PLC0415
        except ImportError as exc:
            raise ArgosUnavailable(
                "缺少 argostranslate。安装（注意 --no-deps，避免拖入 torch）：\n"
                "  .venv\\Scripts\\python.exe -m pip install --no-deps argostranslate\n"
                "  .venv\\Scripts\\python.exe -m pip install sentencepiece ctranslate2 packaging"
            ) from exc
        return package, translate

    def available(self) -> tuple[bool, str]:
        """不抛异常；检查包是否已安装 + 语言对是否已下载。"""
        try:
            package, translate = self._load()
        except ArgosUnavailable as exc:
            return False, str(exc).splitlines()[0]
        try:
            installed = package.get_installed_packages()
            pairs = {(p.from_code, p.to_code) for p in installed}
            if (self.from_code, self.to_code) in pairs:
                return True, f"ok ({self.from_code}->{self.to_code})"
            return False, f"语言包未安装；已装: {sorted(pairs)[:5]}。运行 hsr fetch-argos 或 ensure_package()"
        except Exception as exc:  # noqa: BLE001
            return False, f"argostranslate 异常: {exc}"

    def ensure_package(self, *, timeout_s: int = 300) -> str:
        """尝试下载并安装 zh->en 语言包；失败时给出可执行提示。"""
        package, _translate = self._load()
        try:
            package.update_package_index()
            avail = package.get_available_packages()
            match = next((p for p in avail if p.from_code == self.from_code and p.to_code == self.to_code), None)
            if match is None:
                raise ArgosUnavailable(f"索引里没有 {self.from_code}->{self.to_code} 语言包")
            path = match.download()
            package.install_from_path(path)
            self._ready = True
            return str(path)
        except ArgosUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ArgosUnavailable(
                f"Argos 语言包安装失败：{exc}\n"
                "通常是包索引（raw.githubusercontent.com）不可达；可手动下载 .argosmodel 后 "
                "`argostranslate.package.install_from_path(path)`"
            ) from exc

    # ------------------------------------------------------------------ translate

    def translate(self, items: list[TranslateItem], *, context: list[str] | None = None) -> list[str]:
        _package, translate = self._load()
        ok, why = self.available()
        if not ok:
            raise ArgosUnavailable(why)
        out: list[str] = []
        for it in items:
            try:
                text = translate.translate(it.text, self.from_code, self.to_code)
            except Exception as exc:  # noqa: BLE001
                raise ArgosUnavailable(f"Argos 翻译失败（{it.segment_id}）：{exc}") from exc
            text = tidy_spacing(text)
            if self.max_chars:
                text, _ = clamp_translation(text, self.max_chars)
            out.append(text)
        return out

    def close(self) -> None:
        return None
