"""本地服务端（GUI 后端）。"""

from __future__ import annotations

from .app import create_app, default_runs_root, project_root

__all__ = ["create_app", "default_runs_root", "project_root"]
