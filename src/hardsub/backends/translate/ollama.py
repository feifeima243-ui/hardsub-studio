"""Ollama 本地 LLM 翻译后端（HTTP，不依赖 ollama python 包）。

为什么直接用 HTTP：
- 少一个依赖；Ollama 的 `/api/chat` 足够稳定；
- 超时/重试/并发都由我们自己控制，便于做"批失败 → 单条重试"。

显存约束（本机 8 GB）：7B Q4 约 4.7 GB 能跑，但要关掉其它占卡程序；
3B Q4 约 2 GB，更稳。`available()` 会探测 `/api/tags` 里是否已有该模型。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from ...config import OllamaCfg
from ...errors import HsrError
from ...runtime.resource import ollama_release
from .base import TokenUsage, TranslateItem, clamp_translation, tidy_spacing
from .prompt import build_user_prompt, parse_numbered_reply, system_prompt_for


class OllamaUnavailable(HsrError):
    exit_code = 12


@dataclass
class OllamaBackend:
    cfg: OllamaCfg
    target_lang: str = "en"        # 决定 system prompt（zh / en）
    model_override: str | None = None   # 界面选中的模型；为空则用配置里的
    usage: TokenUsage = field(default_factory=TokenUsage)
    timeout_s: int = 120
    max_chars: int | None = None
    glossary: dict[str, str] | None = None
    retries: int = 2
    name = "ollama"
    unloaded: bool = False

    # ------------------------------------------------------------------ probe

    def _post(self, path: str, payload: dict) -> dict:
        url = self.cfg.endpoint.rstrip("/") + path
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:300]
            raise OllamaUnavailable(f"Ollama 返回 {exc.code}: {body}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise OllamaUnavailable(
                f"连不上 Ollama（{self.cfg.endpoint}）：{exc}\n"
                "确认 `ollama serve` 在跑，或改 translate.ollama.endpoint"
            ) from exc

    def available(self) -> tuple[bool, str]:
        try:
            with urllib.request.urlopen(self.cfg.endpoint.rstrip("/") + "/api/tags", timeout=5) as resp:
                tags = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - 探测阶段不允许抛
            return False, f"Ollama 未就绪: {exc}"
        names = {m.get("name", "") for m in tags.get("models", [])}
        want = self.cfg.model
        if want not in names:
            # 允许 "qwen2.5:7b-instruct" 与 "qwen2.5:7b-instruct-q4_K_M" 之类前缀匹配
            base = want.split(":")[0]
            if not any(n.startswith(base) for n in names):
                return False, f"模型 {want} 未下载；已装: {sorted(names)[:5]}"
        return True, f"ok ({want})"

    @property
    def model(self) -> str:
        """实际使用的模型名：界面选择 > 配置默认。"""
        return self.model_override or self.cfg.model

    # ------------------------------------------------------------------ translate

    def translate(self, items: list[TranslateItem], *, context: list[str] | None = None) -> list[str]:
        target = self.target_lang
        prompt = build_user_prompt(
            items, context=context, glossary=self.glossary, max_chars=self.max_chars,
            target_lang=target,
        )
        payload = {
            "model": self.model,
            "stream": False,
            "options": {"temperature": self.cfg.temperature, "num_ctx": self.cfg.num_ctx},
            "messages": [
                {"role": "system", "content": system_prompt_for(target)},
                {"role": "user", "content": prompt},
            ],
        }
        last_err: Exception | None = None
        for attempt in range(self.retries + 1):
            t0 = time.perf_counter()
            try:
                resp = self._post("/api/chat", payload)
                # Ollama 用 prompt_eval_count / eval_count 表示 token 数
                self.usage.add(resp.get("prompt_eval_count"), resp.get("eval_count"))
                content = (resp.get("message") or {}).get("content", "")
                parsed = parse_numbered_reply(content, len(items))
                if parsed is None:
                    raise OllamaUnavailable(
                        f"回复条数不符（期望 {len(items)}）：{content[:120]!r}"
                    )
                out: list[str] = []
                for text in parsed:
                    t = tidy_spacing(text)
                    if self.max_chars:
                        t, _ = clamp_translation(t, self.max_chars)
                    out.append(t)
                return out
            except OllamaUnavailable as exc:
                last_err = exc
                if attempt < self.retries:
                    time.sleep(1.0 + attempt)
                    continue
                raise
            finally:
                _ = time.perf_counter() - t0
        raise OllamaUnavailable(str(last_err))

    def close(self) -> None:
        """阶段结束立刻卸载模型，把 2.4~5 GB 显存让给后续阶段（M5 擦除）。

        Ollama 默认 keep_alive=5m，不显式卸载的话 LaMa 起跑时很可能 OOM。
        """
        self.unloaded = ollama_release(self.cfg.endpoint, self.model)
