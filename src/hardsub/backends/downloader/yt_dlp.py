"""yt-dlp 下载后端：只做"把 URL 下载成本地文件并返回路径"这一件事。

约束（v1.2 主线二）：
- 不依赖 WebSocket、不依赖 Qt；进度只通过 ``progress_cb`` 回调，节流/序列化交给上层；
- 默认**不读浏览器 Cookie**；只有显式传入 ``cookie_mode`` 才启用；不写日志、不落盘；
- 不支持 DRM（``has_drm`` 直接拒绝，不尝试绕过）；
- 播放列表**明确拒绝**（只支持单个视频链接；用 ``noplaylist=True`` 处理 "watch?v=..&list=.." 这类带列表参数的单视频链接）；
- URL 只允许 http/https（拒绝 file:/javascript:/本地路径/ftp 等）；
- 文件名由本模块做 Windows 安全清洗后写进 ``outtmpl``（``windowsfilenames`` 兜底）；
- 取消/失败不抛未捕获异常：统一抛 ``DownloadError`` 子类，并清理本次下载产生的半成品；
- 用 ``ydl_factory`` / ``ydl_opts`` 可注入，单测用 fake YoutubeDL，不联网。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

from ...errors import HsrError

ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_COOKIE_BROWSERS = ("chrome", "edge", "firefox")
TEMP_SUFFIXES = (".part", ".ytdl", ".temp")

_ILLEGAL_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WIN_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class DownloadError(HsrError):
    """下载失败基类（上层据此给用户中文提示）。"""

    exit_code = 21


class InvalidUrlError(DownloadError):
    pass


class PlaylistNotSupportedError(DownloadError):
    pass


class DrmNotSupportedError(DownloadError):
    pass


class DownloadCancelled(DownloadError):
    """用户取消：与普通失败区分开，上层可据此静默处理。"""

    cancelled = True


# --------------------------------------------------------------------------- URL


def validate_url(url: Any) -> str:
    """校验并返回去掉首尾空白的 URL；不合法抛 ``InvalidUrlError``（中文）。"""
    if not isinstance(url, str):
        raise InvalidUrlError("链接必须是文本")
    text = url.strip()
    if not text:
        raise InvalidUrlError("链接为空：请粘贴一个 http/https 视频链接")
    if any(ch.isspace() for ch in text):
        raise InvalidUrlError("链接中不能包含空白字符，请检查是否粘贴完整")

    # 本地路径：盘符、UNC、/ 或 ./ 开头
    if re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith(("\\\\", "/", "./", "../", "~")):
        raise InvalidUrlError("不支持本地文件路径：本地视频请直接拖入窗口；这里只接受 http/https 链接")

    parsed = urlparse(text)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        shown = f"{scheme}:" if scheme else "无协议"
        raise InvalidUrlError(f"不支持的链接协议（{shown}）：只允许 http / https")
    if not parsed.netloc:
        raise InvalidUrlError("链接缺少主机名：请检查 http:// 或 https:// 后面的域名")
    return text


# --------------------------------------------------------------------------- 文件名


def sanitize_filename(title: Any, *, max_length: int = 80) -> str:
    """把标题清洗成 Windows 安全文件名主干（不含扩展名）。

    - 非法字符 ``<>:"/\\|?*`` 与控制字符 → ``_``；
    - ``%`` 替换为 ``_``（避免被 yt-dlp ``outtmpl`` 当成模板占位符）；
    - 去掉首尾空格与尾随点（Windows 会静默吞掉尾随点/空格）；
    - 保留名（CON/PRN/AUX/NUL/COM1..9/LPT1..9）加 ``_`` 前缀；
    - 超长截断（截断后再清一次尾随点/空格）；为空时回退 ``video``。
    """
    name = title if isinstance(title, str) else ""
    name = _ILLEGAL_WIN_CHARS.sub("_", name)
    name = name.replace("%", "_")
    name = name.strip()
    name = name.strip(" .")  # 首尾空格 + 尾随点
    if not name:
        name = "video"
    stem = name.split(".")[0].strip().upper()
    if stem in _RESERVED_WIN_NAMES:
        name = "_" + name
    name = name[: max(1, int(max_length))]
    name = name.strip().strip(" .")
    if not name:
        name = "video"
    # 截断后可能又落到保留名（如刚截成 "CON"）
    if name.split(".")[0].strip().upper() in _RESERVED_WIN_NAMES:
        name = "_" + name
    return name


# --------------------------------------------------------------------------- Cookie


def normalize_cookie_mode(cookie_mode: Any) -> str | None:
    """``None``/空 → 不读 Cookie；只接受 chrome/edge/firefox。"""
    if cookie_mode is None:
        return None
    if not isinstance(cookie_mode, str):
        raise DownloadError("cookie_mode 必须是字符串（chrome / edge / firefox）")
    mode = cookie_mode.strip().lower()
    if mode in ("", "none", "off", "false"):
        return None
    if mode not in ALLOWED_COOKIE_BROWSERS:
        raise DownloadError(
            "cookie_mode 不支持：可用值为 chrome / edge / firefox（默认不读取浏览器 Cookie）"
        )
    return mode


# --------------------------------------------------------------------------- 进度


def _progress_event(data: Mapping[str, Any]) -> dict[str, Any]:
    """稳定的进度事件结构（dict）。"""
    downloaded = data.get("downloaded_bytes")
    total = data.get("total_bytes")
    if total is None:
        total = data.get("total_bytes_estimate")
    downloaded_i = int(downloaded) if isinstance(downloaded, (int, float)) else 0
    total_i = int(total) if isinstance(total, (int, float)) and total > 0 else None
    speed = data.get("speed")
    eta = data.get("eta")
    filename = data.get("filename")
    return {
        "status": data.get("status") if isinstance(data.get("status"), str) else "downloading",
        "downloaded_bytes": max(0, downloaded_i),
        "total_bytes": total_i,
        "percent": round(min(1.0, downloaded_i / total_i), 4) if total_i else None,
        "speed": float(speed) if isinstance(speed, (int, float)) else None,
        "eta": float(eta) if isinstance(eta, (int, float)) else None,
        "filename": filename if isinstance(filename, str) else None,
    }


# --------------------------------------------------------------------------- 错误映射


_ERROR_RULES: list[tuple[re.Pattern[str], str, type[DownloadError]]] = [
    (
        re.compile(r"has_drm|drm protected|drm", re.I),
        "该视频受 DRM 保护，本工具不支持 DRM 内容，无法下载",
        DrmNotSupportedError,
    ),
    (
        re.compile(r"private video|this video is private", re.I),
        "该视频是私密的：需要登录或权限，无法下载（可尝试启用浏览器 Cookie）",
        DownloadError,
    ),
    (
        re.compile(r"members[- ]only|join this channel|channel's members|paid content|rental|purchase", re.I),
        "该视频为会员/付费内容，不支持下载",
        DownloadError,
    ),
    (
        re.compile(r"sign in to confirm your age|age[- ]restricted", re.I),
        "该视频有年龄限制，需要登录后才能下载（可尝试启用浏览器 Cookie）",
        DownloadError,
    ),
    (
        re.compile(r"confirm you.?re not a bot|not a bot|captcha|sign in to confirm|requires login|cookies", re.I),
        "站点要求登录或人机验证（风控）：可尝试启用浏览器 Cookie 后重试，或改用其他链接",
        DownloadError,
    ),
    (
        re.compile(r"unsupported url", re.I),
        "不支持的链接（Unsupported URL）：请确认是视频页面或直链地址",
        DownloadError,
    ),
    (
        re.compile(r"requested format is not available|no video formats found|no formats", re.I),
        "没有可用的下载格式：该视频可能需要登录（可尝试启用浏览器 Cookie）或已失效",
        DownloadError,
    ),
    (
        re.compile(r"video unavailable|this video is unavailable|has been removed|video has been deleted|not available in your country", re.I),
        "视频不可用、已删除或地区受限",
        DownloadError,
    ),
    (
        re.compile(r"name or service not known|getaddrinfo|failed to resolve|name resolution|connection refused|connection reset|timed out|timeout|network is unreachable|urlopen error|proxy", re.I),
        "网络不通或超时：请检查网络/代理后重试",
        DownloadError,
    ),
    (
        re.compile(r"http error 429|too many requests", re.I),
        "请求过于频繁（429）：请稍后重试",
        DownloadError,
    ),
    (
        re.compile(r"http error 403|forbidden", re.I),
        "站点拒绝访问（403）：可能需要登录（可尝试启用浏览器 Cookie）或更换链接",
        DownloadError,
    ),
    (
        re.compile(r"http error 404|not found", re.I),
        "页面不存在（404）：请检查链接是否正确",
        DownloadError,
    ),
    (
        re.compile(r"no suitable extractor|unsupported site|extractor", re.I),
        "没有可用的站点解析器（提取器失效）：请更新程序内置的 yt-dlp 或改用直链",
        DownloadError,
    ),
]


def _translate_error(exc: Exception) -> DownloadError:
    """把 yt-dlp / 网络的异常映射成中文分类错误（不回显任何 Cookie 内容）。"""
    if isinstance(exc, DownloadError):
        return exc
    raw = _ANSI_RE.sub("", str(exc) or "")
    for pattern, message, cls in _ERROR_RULES:
        if pattern.search(raw):
            return cls(message)
    short = raw.strip().replace("\n", " ")[:160]
    return DownloadError(f"下载失败：{short}" if short else "下载失败（未知错误）")


# --------------------------------------------------------------------------- 落盘清理


def _snapshot(outdir: Path) -> set[str]:
    try:
        return {p.name for p in outdir.iterdir()}
    except OSError:
        return set()


def _cleanup_partial(outdir: Path, before: set[str], state: dict[str, Any], stem: str | None) -> None:
    """删掉本次下载产生的临时/半成品文件；已有的旧文件不动。"""
    tracked: set[str] = set()
    for name in state.get("filenames", ()):  # 进度回调里出现过的文件名
        p = Path(name)
        if p.is_file() or p.name:
            tracked.add(p.name)
            tracked.add(p.name + ".part")
            tracked.add(p.name + ".ytdl")
            tracked.add(p.name + ".temp")
    try:
        entries = list(outdir.iterdir())
    except OSError:
        return
    for p in entries:
        if not p.is_file() or p.name in before:
            continue
        low = p.name.lower()
        tempish = low.endswith(TEMP_SUFFIXES) or ".part-frag" in low or ".ytdl" in low
        matches_stem = bool(stem) and p.name.startswith(stem)
        if p.name in tracked or tempish or matches_stem:
            try:
                p.unlink()
            except OSError:
                pass


# --------------------------------------------------------------------------- 主流程


def _default_ydl_factory(opts: dict[str, Any]):
    from yt_dlp import YoutubeDL  # 延迟导入：模块可脱离 yt_dlp 被导入（便于单测/诊断）

    return YoutubeDL(opts)


def _has_drm(info: Mapping[str, Any]) -> bool:
    if info.get("has_drm") or info.get("drm"):
        return True
    for key in ("formats", "requested_formats", "requested_downloads"):
        entries = info.get(key)
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, Mapping) and (entry.get("has_drm") or entry.get("drm")):
                    return True
    return False


def _check_info(info: Any) -> dict[str, Any]:
    if not isinstance(info, dict):
        raise DownloadError("提取视频信息失败：未返回有效结果")
    # 播放列表：明确拒绝（不做批量）
    if info.get("_type") == "playlist" or (
        isinstance(info.get("entries"), list) and info.get("_type") != "url"
    ):
        raise PlaylistNotSupportedError(
            "不支持播放列表：请提供单个视频的链接（如果是带列表参数的单视频链接，请去掉 list 参数或保留 watch?v= 部分）"
        )
    if _has_drm(info):
        raise DrmNotSupportedError("该视频受 DRM 保护，本工具不支持 DRM 内容，无法下载")
    return info


def _resolve_path(
    info: Any, ydl: Any, outdir: Path, before: set[str], stem: str
) -> Path | None:
    """从 info / ydl.prepare_filename / 新文件里找到最终产物。"""
    if isinstance(info, dict):
        filepath = info.get("filepath")
        if isinstance(filepath, str) and Path(filepath).is_file():
            return Path(filepath)
        requested = info.get("requested_downloads")
        if isinstance(requested, list):
            for item in requested:
                if isinstance(item, dict):
                    fp = item.get("filepath")
                    if isinstance(fp, str) and Path(fp).is_file():
                        return Path(fp)
        prepare = getattr(ydl, "prepare_filename", None)
        if callable(prepare):
            try:
                candidate = Path(prepare(info))
                if candidate.is_file():
                    return candidate
            except Exception:  # noqa: BLE001 - prepare_filename 失败时走兜底扫描
                pass
    try:
        candidates = [
            p for p in outdir.iterdir()
            if p.is_file()
            and p.name not in before
            and p.name.startswith(stem)
            and not p.name.lower().endswith(TEMP_SUFFIXES)
        ]
    except OSError:
        candidates = []
    if candidates:
        return max(candidates, key=lambda p: p.stat().st_mtime)
    return None


def download(
    url: str,
    outdir: str | Path,
    *,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: Any = None,
    cookie_mode: str | None = None,
    ydl_factory: Callable[[dict[str, Any]], Any] | None = None,
    ydl_opts: dict[str, Any] | None = None,
    max_title_length: int = 80,
) -> Path:
    """下载单个视频到 ``outdir`` 并返回本地文件 ``Path``。

    - ``progress_cb``：每次进度更新回调一个 dict（见 ``_progress_event``）；
    - ``cancel_event``：任何带 ``is_set()`` 的对象（threading.Event）；置位后尽快中断；
    - ``cookie_mode``：``None`` 默认不读浏览器 Cookie；仅接受 chrome / edge / firefox；
    - ``ydl_factory``：注入 YoutubeDL 工厂（单测用 fake），默认使用真实 yt-dlp；
    - ``ydl_opts``：追加/覆盖 yt-dlp 选项（只用于测试或高级调参）。
    """
    clean_url = validate_url(url)
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    cookie = normalize_cookie_mode(cookie_mode)
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled("下载已取消")

    state: dict[str, Any] = {"filenames": [], "stem": None}
    before = _snapshot(out)
    factory = ydl_factory or _default_ydl_factory

    def hook(data: Mapping[str, Any]) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled("下载已取消")
        filename = data.get("filename")
        if isinstance(filename, str) and filename:
            state["filenames"].append(filename)
        if progress_cb is not None:
            progress_cb(_progress_event(data))

    base_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "windowsfilenames": True,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 30,
        "outtmpl": {"default": str(out / "%(title)s.%(ext)s")},
        "progress_hooks": [hook],
    }
    if cookie:
        base_opts["cookiesfrombrowser"] = (cookie,)
    if ydl_opts:
        base_opts.update(ydl_opts)

    # ---- 阶段 1：取元数据（download=False），用于校验与安全命名
    try:
        with factory(base_opts) as ydl:
            info = ydl.extract_info(clean_url, download=False)
    except DownloadCancelled:
        _cleanup_partial(out, before, state, state.get("stem"))
        raise
    except Exception as exc:  # noqa: BLE001 - 统一转中文错误
        _cleanup_partial(out, before, state, state.get("stem"))
        raise _translate_error(exc) from exc

    if cancel_event is not None and cancel_event.is_set():
        _cleanup_partial(out, before, state, state.get("stem"))
        raise DownloadCancelled("下载已取消")

    checked = _check_info(info)
    title = checked.get("title") or checked.get("id") or "video"
    stem = sanitize_filename(title, max_length=max_title_length)
    state["stem"] = stem

    # ---- 阶段 2：正式下载（用清洗后的文件名写 outtmpl）
    opts = dict(base_opts)
    opts["outtmpl"] = {"default": str(out / f"{stem}.%(ext)s")}
    try:
        with factory(opts) as ydl:
            result = ydl.extract_info(clean_url, download=True)
            path = _resolve_path(result if isinstance(result, dict) else info, ydl, out, before, stem)
    except DownloadCancelled:
        _cleanup_partial(out, before, state, stem)
        raise
    except Exception as exc:  # noqa: BLE001
        _cleanup_partial(out, before, state, stem)
        raise _translate_error(exc) from exc

    if cancel_event is not None and cancel_event.is_set():
        _cleanup_partial(out, before, state, stem)
        raise DownloadCancelled("下载已取消")

    if path is None or not path.is_file():
        _cleanup_partial(out, before, state, stem)
        raise DownloadError("下载完成但未找到输出文件（可能被站点拦截或格式缺失）")
    try:
        size = path.stat().st_size
    except OSError as exc:
        _cleanup_partial(out, before, state, stem)
        raise DownloadError(f"下载完成但无法读取输出文件：{exc}") from exc
    if size <= 0:
        _cleanup_partial(out, before, state, stem)
        raise DownloadError("下载得到的文件为空（0 字节），可能下载被中断或站点返回异常")
    return path


# 兼容旧私有名（内部使用）
_normalize_cookie_mode = normalize_cookie_mode
