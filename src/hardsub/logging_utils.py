"""日志与终端输出。"""

from __future__ import annotations

import logging
from pathlib import Path

from rich.console import Console
from rich.logging import RichHandler

console = Console(highlight=False, soft_wrap=True)


def setup_logging(level: str = "INFO", log_file: Path | None = None, quiet: bool = False) -> logging.Logger:
    root = logging.getLogger("hardsub")
    root.handlers.clear()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.propagate = False

    if not quiet:
        rich_handler = RichHandler(
            console=console,
            show_time=True,
            show_path=False,
            markup=False,
            rich_tracebacks=False,
        )
        rich_handler.setFormatter(logging.Formatter("%(message)s"))
        root.addHandler(rich_handler)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
        root.addHandler(fh)
    return root


def get_logger(name: str = "hardsub") -> logging.Logger:
    return logging.getLogger(name)


FILE_LOGGER = "hardsub.file"


def setup_file_log(path: Path) -> logging.Logger:
    """只写文件的 logger。

    CLI 的进度/阶段消息由 rich 直接打印到终端，若同时挂 RichHandler 会重复输出；
    所以这里单独用一个只带 FileHandler 的 logger 承接落盘。
    """
    lg = logging.getLogger(FILE_LOGGER)
    lg.handlers.clear()
    lg.propagate = False
    lg.setLevel(logging.DEBUG)
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(path, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
        lg.addHandler(fh)
    return lg


def file_log(message: str) -> None:
    logging.getLogger(FILE_LOGGER).info(message)
