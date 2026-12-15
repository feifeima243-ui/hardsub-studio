"""主线二-1：yt-dlp 下载后端单测（全部 fake YDL，不联网）。"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from hardsub.backends.downloader.yt_dlp import (
    DownloadCancelled,
    DownloadError,
    DrmNotSupportedError,
    InvalidUrlError,
    PlaylistNotSupportedError,
    download,
    sanitize_filename,
    validate_url,
)


# --------------------------------------------------------------------------- fake YoutubeDL


class FakeYDL:
    """最小 YoutubeDL 替身：支持 context manager / extract_info / progress hooks。"""

    def __init__(
        self,
        opts: dict,
        *,
        meta: dict | None = None,
        progress: list[tuple[int, int]] | None = None,
        meta_error: Exception | None = None,
        download_error: Exception | None = None,
        write_size: int = 1024,
    ) -> None:
        self.opts = opts
        self.meta = meta if meta is not None else {"title": "Sample Video", "id": "abc"}
        self.progress = progress
        self.meta_error = meta_error
        self.download_error = download_error
        self.write_size = write_size
        self.calls: list[tuple[str, bool]] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):  # noqa: ANN001
        self.calls.append((url, download))
        if not download:
            if self.meta_error is not None:
                raise self.meta_error
            return dict(self.meta)
        if self.download_error is not None:
            raise self.download_error
        outtmpl = (self.opts.get("outtmpl") or {}).get("default", "")
        target = Path(outtmpl.replace("%(ext)s", "mp4"))
        part = Path(str(target) + ".part")
        if self.progress is not None:
            part.write_bytes(b"\x00" * 256)  # 模拟下载中的 .part
            for done, total in self.progress:
                for hook in self.opts.get("progress_hooks", []):
                    hook({"status": "downloading", "downloaded_bytes": done,
                          "total_bytes": total, "speed": 100.0, "eta": 1.0,
                          "filename": str(part)})
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\x00" * self.write_size)
        if part.exists():
            part.unlink()
        info = dict(self.meta)
        info["filepath"] = str(target)
        return info


def _factory(**kwargs):
    created: list[FakeYDL] = []

    def make(opts):
        ydl = FakeYDL(opts, **kwargs)
        created.append(ydl)
        return ydl

    return make, created


# --------------------------------------------------------------------------- URL 校验


@pytest.mark.parametrize("url", [
    "https://example.com/video/123",
    "http://example.com/a.mp4",
    "  https://example.com/watch?v=abc  ",
])
def test_valid_urls_pass(url: str) -> None:
    assert validate_url(url) == url.strip()


@pytest.mark.parametrize("url", [
    "file:///C:/videos/a.mp4",
    "javascript:alert(1)",
    "ftp://example.com/a.mp4",
    "C:\\videos\\a.mp4",
    "/etc/passwd",
    "\\\\server\\share\\a.mp4",
    "",
    "   ",
    "not a url",
    "https://",
])
def test_invalid_urls_rejected(url: str) -> None:
    with pytest.raises(InvalidUrlError):
        validate_url(url)


def test_local_path_error_is_chinese() -> None:
    with pytest.raises(InvalidUrlError) as excinfo:
        validate_url("C:\\videos\\a.mp4")
    assert "本地" in str(excinfo.value)


# --------------------------------------------------------------------------- 成功路径


def test_download_success_returns_path(tmp_path: Path) -> None:
    factory, created = _factory(meta={"title": "My Video", "id": "v1"})
    out = tmp_path / "downloads"
    path = download("https://example.com/watch?v=v1", out, ydl_factory=factory)
    assert isinstance(path, Path)
    assert path.is_file()
    assert path.parent == out
    assert path.stat().st_size > 0
    assert len(created) >= 1
    opts = created[0].opts
    assert opts["noplaylist"] is True
    assert opts["windowsfilenames"] is True
    assert "cookiesfrombrowser" not in opts
    assert created[0].calls[0] == ("https://example.com/watch?v=v1", False)


def test_download_creates_outdir(tmp_path: Path) -> None:
    factory, _ = _factory()
    out = tmp_path / "a" / "b" / "downloads"
    path = download("https://example.com/v", out, ydl_factory=factory)
    assert out.is_dir() and path.parent == out


def test_download_empty_file_rejected(tmp_path: Path) -> None:
    factory, _ = _factory(write_size=0)
    with pytest.raises(DownloadError):
        download("https://example.com/v", tmp_path / "dl", ydl_factory=factory)


def test_download_uses_sanitized_title_for_outtmpl(tmp_path: Path) -> None:
    factory, created = _factory(meta={"title": 'a<b>c:d?e*f|g"h/i%j', "id": "x"})
    out = tmp_path / "dl"
    path = download("https://example.com/v", out, ydl_factory=factory)
    expected_stem = sanitize_filename('a<b>c:d?e*f|g"h/i%j')
    assert path.stem == expected_stem
    assert path.name.startswith(expected_stem)
    assert created[0].opts["outtmpl"]["default"].startswith(str(out))


# --------------------------------------------------------------------------- 进度回调


def test_progress_callback_events_are_stable(tmp_path: Path) -> None:
    events: list[dict] = []
    factory, _ = _factory(progress=[(250, 1000), (1000, 1000)])
    download("https://example.com/v", tmp_path / "dl", ydl_factory=factory, progress_cb=events.append)
    assert len(events) == 2
    for event in events:
        assert {"status", "downloaded_bytes", "total_bytes", "percent", "speed", "eta", "filename"} <= set(event)
    assert events[0]["percent"] == pytest.approx(0.25)
    assert events[1]["percent"] == pytest.approx(1.0)
    assert events[0]["downloaded_bytes"] == 250
    assert events[0]["total_bytes"] == 1000


# --------------------------------------------------------------------------- DRM / 播放列表


def test_drm_rejected(tmp_path: Path) -> None:
    factory, _ = _factory(meta={"title": "Protected", "has_drm": True})
    with pytest.raises(DrmNotSupportedError) as excinfo:
        download("https://example.com/v", tmp_path / "dl", ydl_factory=factory)
    assert "DRM" in str(excinfo.value)


def test_drm_in_formats_rejected(tmp_path: Path) -> None:
    factory, _ = _factory(meta={"title": "P", "formats": [{"format_id": "1", "has_drm": True}]})
    with pytest.raises(DrmNotSupportedError):
        download("https://example.com/v", tmp_path / "dl", ydl_factory=factory)


def test_playlist_rejected(tmp_path: Path) -> None:
    factory, _ = _factory(meta={"_type": "playlist", "entries": [{"id": "1"}]})
    with pytest.raises(PlaylistNotSupportedError) as excinfo:
        download("https://example.com/playlist?list=abc", tmp_path / "dl", ydl_factory=factory)
    assert "播放列表" in str(excinfo.value)


# --------------------------------------------------------------------------- 错误映射


@pytest.mark.parametrize("raw,expect", [
    ("ERROR: Unsupported URL: https://example.com/x", "Unsupported URL"),
    ("ERROR: Private video. Sign in if you've been granted access", "私密"),
    ("ERROR: Join this channel to get access to members-only content", "会员"),
    ("ERROR: Sign in to confirm your age. This video may be inappropriate for some users", "年龄"),
    ("ERROR: Sign in to confirm you're not a bot", "人机验证"),
    ("ERROR: Video unavailable", "不可用"),
    ("ERROR: Requested format is not available", "格式"),
    ("ERROR: [Errno 11001] getaddrinfo failed", "网络"),
    ("ERROR: HTTP Error 429: Too Many Requests", "429"),
    ("ERROR: HTTP Error 403: Forbidden", "403"),
    ("ERROR: something completely unexpected", "下载失败"),
])
def test_error_messages_are_mapped_to_chinese(tmp_path: Path, raw: str, expect: str) -> None:
    factory, _ = _factory(meta_error=Exception(raw))
    with pytest.raises(DownloadError) as excinfo:
        download("https://example.com/v", tmp_path / "dl", ydl_factory=factory)
    message = str(excinfo.value)
    assert expect in message, f"{raw!r} -> {message!r}"
    assert "getaddrinfo" not in message or expect == "网络"


def test_plain_download_error_at_download_phase(tmp_path: Path) -> None:
    factory, _ = _factory(download_error=Exception("ERROR: Video unavailable"))
    with pytest.raises(DownloadError) as excinfo:
        download("https://example.com/v", tmp_path / "dl", ydl_factory=factory)
    assert "不可用" in str(excinfo.value)


# --------------------------------------------------------------------------- 取消与清理


def test_cancel_before_start(tmp_path: Path) -> None:
    event = threading.Event()
    event.set()
    factory, created = _factory()
    with pytest.raises(DownloadCancelled):
        download("https://example.com/v", tmp_path / "dl", ydl_factory=factory, cancel_event=event)
    assert created == []


def test_cancel_during_download_cleans_part(tmp_path: Path) -> None:
    event = threading.Event()
    out = tmp_path / "dl"

    events: list[dict] = []

    def on_progress(data: dict) -> None:
        events.append(data)
        event.set()  # 第一次进度回调后取消

    factory, _ = _factory(progress=[(100, 1000), (200, 1000)])
    with pytest.raises(DownloadCancelled):
        download("https://example.com/v", out, ydl_factory=factory, progress_cb=on_progress, cancel_event=event)
    assert events, "取消前应收到过进度回调"
    leftovers = [p.name for p in out.iterdir()] if out.exists() else []
    assert not any(n.endswith((".part", ".ytdl", ".temp")) for n in leftovers), leftovers
    assert leftovers == [], f"取消后不应留下半成品: {leftovers}"


def test_cancel_is_distinguishable_from_failure() -> None:
    assert issubclass(DownloadCancelled, DownloadError)
    assert getattr(DownloadCancelled("x"), "cancelled", False) is True


# --------------------------------------------------------------------------- 文件名清洗


def test_sanitize_illegal_chars() -> None:
    assert sanitize_filename('a<b>c:d"e/f\\g|h?i*j') == "a_b_c_d_e_f_g_h_i_j"


def test_sanitize_trailing_dots_and_spaces() -> None:
    assert sanitize_filename("title...   ") == "title"
    assert sanitize_filename("  title  ") == "title"


def test_sanitize_reserved_names() -> None:
    for name in ("CON", "prn", "Aux", "NUL", "COM1", "LPT9"):
        result = sanitize_filename(name)
        assert result.startswith("_"), f"{name} -> {result}"
        assert result != name


def test_sanitize_long_title_truncated() -> None:
    result = sanitize_filename("x" * 300, max_length=80)
    assert len(result) <= 80
    assert result


def test_sanitize_percent_and_empty() -> None:
    assert "%(title)s" not in sanitize_filename("100% %(title)s")
    assert sanitize_filename("") == "video"
    assert sanitize_filename("   ") == "video"


# --------------------------------------------------------------------------- Cookie 约束


def test_cookie_default_off(tmp_path: Path) -> None:
    factory, created = _factory()
    download("https://example.com/v", tmp_path / "dl", ydl_factory=factory)
    assert "cookiesfrombrowser" not in created[0].opts


def test_cookie_mode_passed_only_when_explicit(tmp_path: Path) -> None:
    factory, created = _factory()
    download("https://example.com/v", tmp_path / "dl", ydl_factory=factory, cookie_mode="chrome")
    assert created[0].opts["cookiesfrombrowser"] == ("chrome",)


def test_cookie_mode_invalid_rejected(tmp_path: Path) -> None:
    with pytest.raises(DownloadError):
        download("https://example.com/v", tmp_path / "dl", cookie_mode="safari")


def test_cookie_not_in_error_message(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    factory, _ = _factory(meta_error=Exception("ERROR: Sign in to confirm you're not a bot"))
    import logging

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(DownloadError) as excinfo:
            download("https://example.com/v", tmp_path / "dl", ydl_factory=factory, cookie_mode="firefox")
    message = str(excinfo.value)
    assert "firefox" not in message.lower()
    assert all("firefox" not in r.getMessage().lower() for r in caplog.records)
