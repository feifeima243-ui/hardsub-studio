"""根目录的启动器入口（开发用）。

真正的实现在 ``hardsub.desktop_launcher``，这样打好的 exe 和源码运行走同一套逻辑。
这里保留 re-export，方便脚本与测试直接 ``import launcher``。
"""

from __future__ import annotations

import sys

from hardsub.desktop_launcher import free_port, kill_tree, main, wait_health

__all__ = ["main", "free_port", "wait_health", "kill_tree"]

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
