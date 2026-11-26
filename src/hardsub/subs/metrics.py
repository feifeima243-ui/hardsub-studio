"""文本距离指标：CER / WER。评估与 OCR 自检共用，避免两套实现算出两个数。"""

from __future__ import annotations

import re

_WS_PUNCT = re.compile(r"[\s，。！？、；：""''（）《》…—,.!?;:\"'()\[\]%-]+")


def normalize(text: str) -> str:
    """去掉空白与标点，只保留可比较的字符。CER 主指标用它。"""
    return _WS_PUNCT.sub("", text or "")


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def cer(ref: str, hyp: str, *, use_normalize: bool = True) -> float:
    r = normalize(ref) if use_normalize else (ref or "").strip()
    h = normalize(hyp) if use_normalize else (hyp or "").strip()
    if not r:
        return 0.0 if not h else 1.0
    return levenshtein(r, h) / len(r)


def wer(ref: str, hyp: str) -> float:
    rw = (ref or "").split()
    hw = (hyp or "").split()
    if not rw:
        return 0.0 if not hw else 1.0
    return levenshtein(rw, hw) / len(rw)


def cjk_latin_split(text: str) -> tuple[str, str]:
    cjk = "".join(ch for ch in text if not ch.isascii() and ch.strip())
    latin = "".join(ch for ch in text if ch.isascii() and (ch.isalnum() or ch in "-_./"))
    return cjk, latin
