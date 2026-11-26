"""faster-whisper（CTranslate2 / CPU int8）后端。

M3 实测要点（写入报告）：
- 不需要 torch：走 ctranslate2 + onnxruntime（VAD）；
- huggingface.co 在本机不可达，**必须** 走 hf-mirror；``HF_ENDPOINT`` 要在 import 前设置；
- CPU int8 下 small 的 RTF 约 0.2~0.4，32s 音频 8~12s。
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field

import psutil

from ...config import AsrCfg
from ...errors import HsrError
from .base import AsrSegment, AsrWord


class AsrUnavailable(HsrError):
    exit_code = 10


@dataclass
class FasterWhisperBackend:
    cfg: AsrCfg
    _model: object | None = field(default=None, init=False, repr=False)
    name = "faster_whisper"

    def _prepare_env(self) -> None:
        choice = self.cfg.hf_endpoint
        if choice in ("auto", "hf_mirror"):
            os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
        if choice == "official":
            os.environ.pop("HF_ENDPOINT", None)

    def load(self) -> None:
        if self._model is not None:
            return
        self._prepare_env()
        try:
            from faster_whisper import WhisperModel  # noqa: PLC0415
        except ImportError as exc:  # pragma: no cover
            raise AsrUnavailable(
                "缺少 faster-whisper。安装：\n  .venv\\Scripts\\python.exe -m pip install faster-whisper"
            ) from exc
        try:
            self._model = WhisperModel(self.cfg.model, device="cpu", compute_type=self.cfg.compute_type)
        except Exception as exc:  # noqa: BLE001
            raise AsrUnavailable(
                f"加载 Whisper 模型失败（{self.cfg.model}/{self.cfg.compute_type}）：{exc}\n"
                "若卡在下载，设置 HF_ENDPOINT=https://hf-mirror.com 或改 asr.hf_endpoint: hf_mirror"
            ) from exc

    def transcribe(self, wav_path: str) -> tuple[list[AsrSegment], dict]:
        self.load()
        assert self._model is not None
        proc = psutil.Process()
        mem_before = proc.memory_info().rss
        peak = mem_before
        t0 = time.perf_counter()

        segments, info = self._model.transcribe(  # type: ignore[attr-defined]
            wav_path,
            language=self.cfg.language,
            beam_size=self.cfg.beam_size,
            word_timestamps=self.cfg.word_timestamps,
            vad_filter=self.cfg.vad_filter,
        )

        out: list[AsrSegment] = []
        for seg in segments:
            words = [
                AsrWord(w=w.word.strip(), start=float(w.start), end=float(w.end), prob=float(getattr(w, "probability", 1.0)))
                for w in (seg.words or [])
                if w.word.strip()
            ]
            out.append(AsrSegment(start=float(seg.start), end=float(seg.end), text=seg.text.strip(), words=words))
            peak = max(peak, proc.memory_info().rss)

        elapsed = time.perf_counter() - t0
        duration = float(getattr(info, "duration", 0.0) or 0.0)
        meta = {
            "engine": self.name,
            "model": self.cfg.model,
            "compute_type": self.cfg.compute_type,
            "language": getattr(info, "language", self.cfg.language),
            "duration_s": round(duration, 3),
            "elapsed_s": round(elapsed, 2),
            "rtf": round(elapsed / duration, 3) if duration > 0 else None,
            "peak_rss_mb": round(peak / (1024**2)),
            "rss_before_mb": round(mem_before / (1024**2)),
            "n_segments": len(out),
            "n_words": sum(len(s.words) for s in out),
        }
        return out, meta
