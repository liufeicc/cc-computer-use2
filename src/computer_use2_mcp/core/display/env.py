"""目标显示与子进程环境（core.display.env）。

和原工程相同，子进程的 DISPLAY 只能来自本显示管理器，绝不直接读宿主的
`os.environ["DISPLAY"]`；不同之处是 Linux 不再有 real 回落：Weston 未就绪时
`effective_display()` 直接抛错，避免把注入/截图打到用户真实桌面。
"""
from __future__ import annotations

import os

from ...utils.errors import SandboxUnavailableError
from .constants import MODE_ISOLATED, _strip_frozen_lib_path, log


class EnvMixin:
    """解析内层 Xwayland 显示、构造系统工具与应用的环境。"""

    def effective_display(self) -> str:
        """所有 xdotool/截图/几何查询使用的内层显示；未就绪时拒绝。"""
        if not self.is_sandbox_up():
            raise SandboxUnavailableError(
                "Weston 窗口尚未就绪或已退出；本会话不会回落到宿主 DISPLAY。"
            )
        if not self._sandbox_display:
            raise SandboxUnavailableError("Weston 内层 Xwayland 显示号未知。")
        return self._sandbox_display

    def env_for(self, display: str | None = None) -> dict:
        """给 xdotool/xclip/wmctrl 等系统工具的 env。

        改动点：
          - `DISPLAY` 固定为内层 Xwayland；
          - 去掉 `WAYLAND_DISPLAY`，避免 Xwayland 里的应用误连宿主 Wayland；
          - 去掉私有 a11y 总线地址（它不是给系统工具用的）；
          - 去掉冻结产物带来的库路径。
        """
        target = display if display is not None else self.effective_display()
        env = dict(os.environ)
        env["DISPLAY"] = target
        env.pop("WAYLAND_DISPLAY", None)
        env.pop("AT_SPI_BUS_ADDRESS", None)
        env["XDG_SESSION_TYPE"] = "x11"
        _strip_frozen_lib_path(env)
        return env

    def app_env(self, display: str | None = None) -> dict:
        """给 launch_app 启动的应用：内层 X11 + 私有 AT-SPI 总线。

        强制走 X11 是关键：不让 GTK/Qt 因为宿主残留的 Wayland 环境变量把窗口
        开到宿主合成器上；Kiosk 只管理当前 Weston 里的 Xwayland 客户端。
        """
        env = self.env_for(display)
        if self._mode == MODE_ISOLATED:
            env["AT_SPI_BUS_ADDRESS"] = self.sandbox_at_spi_bus()
        env["GDK_BACKEND"] = "x11"
        env["QT_QPA_PLATFORM"] = "xcb"
        env["XDG_SESSION_TYPE"] = "x11"
        return env
