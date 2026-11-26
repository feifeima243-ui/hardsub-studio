"""空格恢复：在中英混排里补回 OCR 吞掉的空格。

为什么放在 align 阶段而不是翻译前（M3 评审决定）：
align 本来就要拿 OCR 文本和 ASR 文本对齐，ASR 自带词边界（word_timestamps），
这是"最自然、信息最全"的修复点。放到翻译 prompt 里打补丁属于治标。

两条规则：
1. CJK 与拉丁/数字相邻 → 插一个空格；
2. ASR 已识别为**单一 token** 的混合词（iPhone / WiFi / SFExpress）受保护：
   内部不插空格，且 OCR 若把它拆成 "i Phone" 也会被合回去。
"""

from __future__ import annotations

import re

CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
CJK_LATIN = re.compile(rf"([{CJK}])([A-Za-z0-9])")
LATIN_CJK = re.compile(rf"([A-Za-z0-9])([{CJK}])")
MULTI_SPACE = re.compile(r"\s{2,}")

# 受保护的混合词：长度 >= 3，且同时含拉丁与数字/大小写变化（iPhone/WiFi/SFExpress/48h）
_MIXED_TOKEN = re.compile(rf"^(?=.*[A-Za-z])(?=.*[0-9A-Z])[A-Za-z0-9][A-Za-z0-9\-./]*$")


def _protected_tokens(asr_tokens: list[str] | None) -> list[str]:
    out: list[str] = []
    for tok in asr_tokens or []:
        t = tok.strip()
        if len(t) < 3 or not _MIXED_TOKEN.match(t):
            continue
        # 纯小写全词（price/express）也可能是普通英文词，但保护它们无副作用
        out.append(t)
    # 长的优先，避免 "iPhone" 被 "Phone" 抢先匹配
    return sorted(set(out), key=len, reverse=True)


def restore_spacing(text: str, asr_tokens: list[str] | None = None) -> tuple[str, list[str]]:
    """返回 (修复后文本, 应用的操作列表)。"""
    ops: list[str] = []
    if not text:
        return text, ops

    original = text
    protected = _protected_tokens(asr_tokens)

    # 1) 把被拆开的受保护词合回去（只在匹配片段确实含空格时才替换）
    for tok in protected:
        pattern = re.compile(r"\s*".join(re.escape(ch) for ch in tok), re.IGNORECASE)
        m = pattern.search(text)
        if m and " " in m.group(0) and " " not in tok:
            new_text, n = pattern.subn(tok, text)
            if n and new_text != text:
                ops.append(f"join:{tok}")
                text = new_text

    # 2) 中英边界补空格
    for _ in range(2):  # 双向各跑一次，避免 "中文A英文B" 只修一半
        text, n1 = CJK_LATIN.subn(r"\1 \2", text)
        text, n2 = LATIN_CJK.subn(r"\1 \2", text)
        if n1 + n2:
            ops.append(f"space:{n1 + n2}")
        else:
            break

    text = MULTI_SPACE.sub(" ", text).strip()
    if text != original and not ops:
        ops.append("normalize")
    return text, ops


def space_errors(text: str) -> int:
    """估算空格错误数：CJK 与拉丁相邻但没空格的位置数（越小越好）。"""
    return len(CJK_LATIN.findall(text)) + len(LATIN_CJK.findall(text))
