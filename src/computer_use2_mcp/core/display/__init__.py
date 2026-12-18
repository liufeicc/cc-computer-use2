"""Weston 显示目标管理（core.display）。

这是原工程 Xephyr 显示层的替代品：
  - 一个 MCP 会话对应一个可见的 Weston（x11-backend + kiosk shell）+ 内层 Xwayland；
  - 所有注入/截图/几何都指向内层 Xwayland 或 Weston 合成器；
  - 宿主 Weston 窗口由输入守卫保护，关闭用户接管时物理键鼠不会进入窗口；
  - 截图通过 weston-screenshooter 获取，只包含 Weston 内部画面；
  - 启动失败直接拒绝，不提供 real / 宿主机回落。

对上层保留与原工程相同的 `display.MANAGER` / `display.effective_display()` /
`display.env_for()` / `display.app_env()` 入口，方便 coordinator 与 Linux backend
沿用原有调用。
"""

from __future__ import annotations

import atexit  # noqa: F401
import os  # noqa: F401
import shutil  # noqa: F401
import subprocess  # noqa: F401
import tempfile  # noqa: F401
import threading  # noqa: F401
import time  # noqa: F401

from .constants import (  # noqa: F401
    DEFAULT_SANDBOX_SCREEN,
    ENV_MODE,
    ENV_SANDBOX_AT_SPI_BUS,
    ENV_SANDBOX_SCREEN,
    MODE_ISOLATED,
    MODE_REAL,
    _DEAD_AT_SPI_BUS,
    _strip_frozen_lib_path,
    log,
)
from .manager import (  # noqa: F401
    MANAGER,
    DisplayManager,
    app_env,
    effective_display,
    ensure_started,
    env_for,
    host_display,
    start,
)
