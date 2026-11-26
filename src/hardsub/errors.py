"""异常层级。CLI 顶层统一捕获 HsrError，打印可读信息而不是 traceback。"""

from __future__ import annotations


class HsrError(Exception):
    """所有可预期错误的基类。"""

    exit_code = 1


class ConfigError(HsrError):
    exit_code = 2


class ToolchainError(HsrError):
    """ffmpeg/ffprobe 缺失或能力不足。"""

    exit_code = 3


class StageError(HsrError):
    exit_code = 4


class CacheError(HsrError):
    exit_code = 5


class ReviewRequired(HsrError):
    """需要人工确认但以非交互方式运行。"""

    exit_code = 6
