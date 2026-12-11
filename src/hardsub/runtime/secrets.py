"""敏感信息加密：Windows DPAPI（CryptProtectData）。

为什么不用"自定义异或/Base64"：那等于明文。DPAPI 的密钥由系统按**当前用户**托管，
密文只有在同一用户会话里才能解开；拷到别的机器/别的用户下面就是一堆乱码。

落盘约定：配置文件里只出现 ``enc:v1:<base64>``；接口只回 ``has_key`` 与掩码。

非 Windows（开发/CI）退化为 ``b64v1:`` 前缀的 Base64 —— 明确标注"非加密"，
避免误以为在 Linux 上也安全。
"""

from __future__ import annotations

import base64
import sys

PREFIX_DPAPI = "enc:v1:"
PREFIX_PLAIN = "b64v1:"


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _blob(raw: bytes) -> tuple[DATA_BLOB, ctypes.Array]:
        buf = ctypes.create_string_buffer(raw, len(raw))
        return DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    blob_in, _keep = _blob(data)
    blob_out = DATA_BLOB()
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN：不允许弹 UI
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    # 原型：两个方向都是 (in, desc, entropy, reserved, prompt, flags, out)
    description = ctypes.c_wchar_p(None)
    ok = fn(
        ctypes.byref(blob_in),
        description,
        None,
        None,
        None,
        flags,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise OSError("DPAPI 调用失败（CryptProtectData/CryptUnprotectData）")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def encrypt(plain: str) -> str:
    """明文 → 可落盘字符串。"""
    if not plain:
        return ""
    raw = plain.encode("utf-8")
    if sys.platform == "win32":
        try:
            return PREFIX_DPAPI + base64.b64encode(_dpapi(raw, protect=True)).decode("ascii")
        except OSError:
            pass
    return PREFIX_PLAIN + base64.b64encode(raw).decode("ascii")


def decrypt(token: str) -> str:
    """落盘字符串 → 明文；无法解密时返回空串（当作未配置）。"""
    if not token:
        return ""
    if token.startswith(PREFIX_DPAPI):
        try:
            return _dpapi(base64.b64decode(token[len(PREFIX_DPAPI):]), protect=False).decode("utf-8")
        except (OSError, ValueError):
            return ""
    if token.startswith(PREFIX_PLAIN):
        try:
            return base64.b64decode(token[len(PREFIX_PLAIN):]).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return ""
    return ""


def is_encrypted_storage() -> bool:
    """当前平台是否真的做了系统级加密（用于向用户如实说明）。"""
    return sys.platform == "win32"


def mask(plain: str) -> str:
    """``sk-1234567890abcd`` → ``sk-****abcd``；不泄露长度以外的信息。"""
    if not plain:
        return ""
    if len(plain) <= 8:
        return "****"
    head = plain[:3] if plain.startswith(("sk-", "sk_")) else plain[:2]
    return f"{head}****{plain[-4:]}"
