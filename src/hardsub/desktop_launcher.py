"""GUI 启动器：先起后端，再起界面，界面退出时把后端一起带走。

两种运行形态：
- **开发**（源码运行）：后端用 ``python -m uvicorn`` 起子进程；
- **打包**（冻结 exe）：没有可用的 python 解释器，后端在本进程的守护线程里跑
  （``uvicorn.Server.run``），退出时置 ``should_exit``。
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

CREATIONFLAGS = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_health(api: str, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{api}/health", timeout=2) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.35)
    return False


def kill_tree(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            timeout=15,
            creationflags=NO_WINDOW,
        )
    try:
        proc.kill()
    except OSError:
        pass


class EmbeddedServer:
    """冻结形态下的内嵌后端（线程）。"""

    def __init__(self, port: int) -> None:
        self.port = port
        self._server = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        import uvicorn

        from hardsub.server.app import create_app

        config = uvicorn.Config(
            create_app(probe=True), host="127.0.0.1", port=self.port, log_level="warning"
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, name="hsr-server", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hardsub-launcher")
    parser.add_argument("--api", default=None, help="复用已运行的后端地址")
    parser.add_argument("--port", type=int, default=0, help="后端端口（0=自动）")
    parser.add_argument("--theme", default="auto", choices=["auto", "light", "dark"])
    parser.add_argument("--screenshot", default=None)
    parser.add_argument("--page", default="home", choices=["home", "history", "settings"])
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--demo-kind", default="running", choices=["running", "ready"])
    args = parser.parse_args(argv)

    try:
        import PySide6  # noqa: F401
        import qfluentwidgets  # noqa: F401
    except ImportError:
        print("缺少 GUI 依赖。请先执行：")
        print(r"  .venv\Scripts\python.exe -m pip install -e .[server,gui]")
        return 2

    proc: subprocess.Popen | None = None
    embedded: EmbeddedServer | None = None

    if args.api:
        api = args.api.rstrip("/")
        print(f"[launcher] 复用后端 {api}", flush=True)
    else:
        port = args.port or free_port()
        api = f"http://127.0.0.1:{port}"
        if is_frozen():
            embedded = EmbeddedServer(port)
            print(f"[launcher] 内嵌后端 {api} ...", flush=True)
            embedded.start()
        else:
            cmd = [
                sys.executable, "-m", "uvicorn",
                "hardsub.server.app:create_app", "--factory",
                "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning",
            ]
            print(f"[launcher] 启动后端 {api} ...", flush=True)
            proc = subprocess.Popen(cmd, creationflags=CREATIONFLAGS | NO_WINDOW)
        if not wait_health(api):
            kill_tree(proc)
            if embedded:
                embedded.stop()
            print("[launcher] 后端启动失败（30s 内未就绪）", flush=True)
            return 3
        print("[launcher] 后端就绪", flush=True)

    gui_argv = ["--api", api, "--theme", args.theme, "--page", args.page]
    if args.screenshot:
        gui_argv += ["--screenshot", args.screenshot]
    if args.demo:
        gui_argv += ["--demo", "--demo-kind", args.demo_kind]

    from hardsub.ui.desktop.main import main as gui_main

    try:
        return gui_main(gui_argv)
    finally:
        kill_tree(proc)
        if embedded is not None:
            embedded.stop()
            print("[launcher] 内嵌后端已停止", flush=True)
        elif proc is not None:
            print("[launcher] 后端已停止", flush=True)
