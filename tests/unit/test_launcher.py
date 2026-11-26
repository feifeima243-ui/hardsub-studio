"""launcher 的辅助函数测试（不拉起 GUI）。"""

from __future__ import annotations

import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import launcher


def test_free_port_is_bindable() -> None:
    port = launcher.free_port()
    assert 1024 < port < 65536
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", port))  # 拿到的端口必须真的能绑


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args) -> None:  # 静音
        pass


def test_wait_health_true_against_stub() -> None:
    server = HTTPServer(("127.0.0.1", 0), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        api = f"http://127.0.0.1:{server.server_port}"
        assert launcher.wait_health(api, timeout=5) is True
    finally:
        server.shutdown()


def test_wait_health_false_when_nothing_listens() -> None:
    port = launcher.free_port()
    start = time.time()
    assert launcher.wait_health(f"http://127.0.0.1:{port}", timeout=1.0) is False
    assert time.time() - start < 5


def test_kill_tree_none_and_finished_are_noops() -> None:
    launcher.kill_tree(None)
    proc = subprocess.Popen(["cmd", "/c", "exit", "0"])
    proc.wait(timeout=10)
    launcher.kill_tree(proc)  # 已退出，不应抛异常


def test_kill_tree_kills_running_process() -> None:
    proc = subprocess.Popen(["cmd", "/c", "ping", "-n", "30", "127.0.0.1"])
    try:
        launcher.kill_tree(proc)
        assert proc.wait(timeout=10) is not None
    finally:
        if proc.poll() is None:  # pragma: no cover
            proc.kill()


def test_gui_deps_importable() -> None:
    pytest.importorskip("PySide6")
    pytest.importorskip("qfluentwidgets")
