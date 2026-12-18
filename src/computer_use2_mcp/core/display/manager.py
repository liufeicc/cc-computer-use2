"""Weston `DisplayManager` 的组装与模块级单例（core.display.manager）。"""

from __future__ import annotations

from .at_spi_bus import AtSpibusMixin
from .env import EnvMixin
from .lifecycle import LifecycleMixin
from .provider import SessionProviderMixin


class DisplayManager(LifecycleMixin, AtSpibusMixin, EnvMixin, SessionProviderMixin):
    """Linux Weston 窗口模式的显示/隔离管理器。

    组合关系：
      - LifecycleMixin：Weston + Xwayland + 宿主输入保护 + 接管按钮 + 截图；
      - AtSpibusMixin：每条会话一个私有 AT-SPI 总线；
      - EnvMixin：DISPLAY 与子进程环境；
      - SessionProviderMixin：对上层提供统一的会话闸门和能力申报。

    与原工程一样，这些 mixin 共享同一个实例状态（显示号、总线、锁等本来就属于
    同一个会话），不是可以拆开重组的独立对象。
    """

    def __init__(self) -> None:
        self._init_lifecycle()
        self._init_at_spi()

    # ---------- 自检 / 诊断 ----------
    def describe(self) -> dict:
        """输出可诊断的当前状态；不主动启动 Weston。"""
        button_pid = None
        if self._takeover is not None:
            proc = getattr(self._takeover, "_proc", None)
            button_pid = proc.pid if proc is not None and proc.poll() is None else None
        return {
            "mode": self._mode,
            "target": self._sandbox_display or "",
            "host": self._host_display,
            "sandbox_display": self._sandbox_display,
            "sandbox_up": self.is_sandbox_up(),
            "weston_pid": (
                self._weston_proc.pid
                if self._weston_proc is not None and self._weston_proc.poll() is None else None
            ),
            "host_window": self._host_window,
            "takeover": self.takeover_active(),
            "takeover_button_pid": button_pid,
            "wayland_display": self._wayland_socket,
            "runtime_dir": str(self._runtime_dir) if self._runtime_dir else None,
            "primary_app_claimed": self._primary_app_claimed,
            "primary_app_pid": self._primary_app_pid,
            "start_error": self._start_error,
        }


# 模块级单例：会话/后端/tools 共用；每个 MCP 进程恰好一个会话。
MANAGER = DisplayManager()


def effective_display() -> str:
    return MANAGER.effective_display()


def env_for(display: str | None = None) -> dict:
    return MANAGER.env_for(display)


def app_env(display: str | None = None) -> dict:
    return MANAGER.app_env(display)


def start() -> dict:
    return MANAGER.start()


def ensure_started() -> dict:
    return MANAGER.ensure_started()


def host_display() -> str:
    return MANAGER.host_display()
