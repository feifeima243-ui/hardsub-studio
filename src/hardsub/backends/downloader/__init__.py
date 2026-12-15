"""视频下载后端（v1.2）：只负责获取本地文件，不依赖 WS/Qt。"""

from .yt_dlp import (
    DownloadCancelled,
    DownloadError,
    DrmNotSupportedError,
    InvalidUrlError,
    PlaylistNotSupportedError,
    download,
    sanitize_filename,
    validate_url,
)

__all__ = [
    "DownloadCancelled",
    "DownloadError",
    "DrmNotSupportedError",
    "InvalidUrlError",
    "PlaylistNotSupportedError",
    "download",
    "sanitize_filename",
    "validate_url",
]
