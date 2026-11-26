"""允许 ``python -m hardsub.ui.desktop`` 直接启动界面。"""

from __future__ import annotations

from .main import main

raise SystemExit(main())
