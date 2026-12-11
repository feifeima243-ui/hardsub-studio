"""OpenAI 兼容后端：`POST {api_base}/chat/completions`。

覆盖 OpenAI 官方与一切"兼容 OpenAI 协议"的服务（千问 dashscope 兼容模式、
DeepSeek、vLLM、Ollama 的 /v1、各类中转站）。

工程要点：
1. **Key 不进命令行**：可执行文件参数会被进程列表看到，所以只从配置或
   ``HSR_OPENAI_API_KEY`` 环境变量读取（服务端在起子进程前注入环境）。
2. **错误要分型**：401/403（Key 错）、429（限流）、5xx（服务端抖动）分别给可执行提示；
   429/5xx 才重试，401 重试没有意义。
3. **Token 统计**：解析 ``usage.prompt_tokens / completion_tokens`` 累加，供成本预估。
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from ...config import OpenAICompatCfg
from ...errors import HsrError
from .base import TokenUsage, TranslateItem, clamp_translation, tidy_spacing
from .prompt import build_user_prompt, parse_numbered_reply, system_prompt_for


class OpenAICompatError(HsrError):
    exit_code = 14


@dataclass
class OpenAICompatBackend:
    cfg: OpenAICompatCfg
    target_lang: str = "en"
    timeout_s: int = 120
    max_chars: int | None = None
    glossary: dict[str, str] | None = None
    retries: int = 2
    api_key_override: str | None = None
    name = "openai_compat"
    usage: TokenUsage = field(default_factory=TokenUsage)

    # ------------------------------------------------------------------ 基础

    @property
    def api_key(self) -> str:
        """优先显式注入（服务端环境变量），其次配置文件。"""
        return (
            self.api_key_override
            or os.environ.get("HSR_OPENAI_API_KEY", "")
            or (self.cfg.api_key if self.cfg.api_key not in ("", "not-needed") else "")
        )

    def _url(self) -> str:
        base = (self.cfg.endpoint or "").rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def available(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "未配置 API Key（设置 → 翻译服务配置，或环境变量 HSR_OPENAI_API_KEY）"
        if not (self.cfg.endpoint or "").startswith("http"):
            return False, f"API Base 不合法：{self.cfg.endpoint!r}"
        return True, f"ok ({self.cfg.model} @ {self.cfg.endpoint})"

    # ------------------------------------------------------------------ 请求

    def _post(self, payload: dict) -> dict:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        req = urllib.request.Request(self._url(), data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:400]
            if exc.code in (401, 403):
                raise OpenAICompatError(
                    f"API Key 无效或无权限（HTTP {exc.code}）。请检查设置里的 API Key。\n{body}"
                ) from exc
            if exc.code == 429:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                hint = f"，建议 {retry_after}s 后重试" if retry_after else ""
                raise OpenAICompatError(f"云端限流（HTTP 429）{hint}。\n{body}") from exc
            if exc.code == 404:
                raise OpenAICompatError(
                    f"接口或模型不存在（HTTP 404）：{self._url()} / model={self.cfg.model}\n{body}"
                ) from exc
            raise OpenAICompatError(f"云端返回 HTTP {exc.code}：{body}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise OpenAICompatError(
                f"连不上云端 API（{self.cfg.endpoint}）：{exc}\n"
                "检查网络/代理，或确认 API Base 是否可访问。"
            ) from exc

    @staticmethod
    def _is_retryable(exc: Exception) -> bool:
        text = str(exc)
        return ("HTTP 429" in text) or ("HTTP 5" in text)

    # ------------------------------------------------------------------ translate

    def translate(self, items: list[TranslateItem], *, context: list[str] | None = None) -> list[str]:
        target = self.target_lang
        prompt = build_user_prompt(
            items,
            context=context,
            glossary=self.glossary,
            max_chars=self.max_chars,
            target_lang=target,
        )
        payload = {
            "model": self.cfg.model,
            "messages": [
                {"role": "system", "content": system_prompt_for(target)},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.2,
            "stream": False,
        }

        last_err: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                resp = self._post(payload)
                choice = (resp.get("choices") or [{}])[0]
                content = (choice.get("message") or {}).get("content", "")
                parsed = parse_numbered_reply(content, len(items))
                if parsed is None:
                    raise OpenAICompatError(
                        f"回复条数不符（期望 {len(items)}）：{content[:160]!r}"
                    )
                usage = resp.get("usage") or {}
                self.usage.add(usage.get("prompt_tokens"), usage.get("completion_tokens"))

                out: list[str] = []
                for text in parsed:
                    t = tidy_spacing(text)
                    if self.max_chars:
                        t, _ = clamp_translation(t, self.max_chars)
                    out.append(t)
                return out
            except OpenAICompatError as exc:
                last_err = exc
                if attempt < self.retries and self._is_retryable(exc):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise
        raise OpenAICompatError(str(last_err))

    def close(self) -> None:  # 无长连接，保持接口一致
        return None
