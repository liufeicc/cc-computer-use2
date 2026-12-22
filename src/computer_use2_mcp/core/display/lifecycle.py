"""Weston 显示生命周期（core.display.lifecycle）。

这一层替代原工程的 Xephyr 生命周期，负责：
  1. 首次工具调用时启动一个可见的 X11 后端 Weston（kiosk shell）+ 内层 Xwayland；
  2. 给该 Weston 宿主窗口装上用户接管输入保护器；
  3. 启动右侧接管图标栏进程（Tk 窗口嵌成 Weston 宿主窗口的子窗口；宿主输入形状放行最右侧一条）；
  4. 提供私有 AT-SPI 总线所需的显示号/环境；
  5. 提供只截 Weston 合成器内部画面的截图；
  6. 失败时直接抛错，绝不回落到宿主真实 DISPLAY。

这里**不启动目标应用**：应用仍由 MCP 的 `launch_app` 启动。Weston 窗口先出现，
输入保护一开始就生效，等待 Agent 启动唯一的主应用。
"""
from __future__ import annotations

import atexit
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from ...utils.errors import ComputerUseError, SandboxUnavailableError
from ...utils.logging import get_logger
from .constants import (
    DEFAULT_SANDBOX_SCREEN,
    ENV_SANDBOX_SCREEN,
    _strip_frozen_lib_path,
)
from .cursor import BlankX11Cursors
from .host_guard import HostInputGuard
from .takeover_control import TakeoverControl

log = get_logger(__name__)

# 新工程同时接受旧变量名和更语义化的名字。旧变量优先保持与 cc-computer-use 的默认
# 参数兼容；两者都没设时使用原来的 1600x1000（不是 demo 的 1024x768）。
ENV_WESTON_SCREEN = "CC_CU_WESTON_SCREEN"
DEFAULT_SCREEN = DEFAULT_SANDBOX_SCREEN

# 可接受的截图长边值；仅做上限检查，防止误填把整屏图暴增。
_MAX_SCREEN_SIDE = 10000


class LifecycleMixin:
    """Weston 窗口、Xwayland、宿主输入守卫与截图的生命周期。"""

    # ---------- 初始化 ----------
    def _init_lifecycle(self) -> None:
        """初始化字段；这里不启动任何进程（惰性启动）。"""
        self._mode = "isolated"
        raw_mode = (os.environ.get("CC_CU_DISPLAY_MODE") or "").strip().lower()
        if raw_mode and raw_mode != "isolated":
            log.warning(
                "Linux 只支持 Weston 窗口模式，忽略 CC_CU_DISPLAY_MODE=%r（不会回落到宿主）",
                raw_mode,
            )
        self._host_display = os.environ.get("DISPLAY") or ":0"
        self._screen = (
            os.environ.get(ENV_WESTON_SCREEN)
            or os.environ.get(ENV_SANDBOX_SCREEN)
            or DEFAULT_SCREEN
        ).strip() or DEFAULT_SCREEN
        self._weston_proc: subprocess.Popen | None = None
        # 兼容 AtSpibusMixin 对“本进程是否自己起了显示”的判断：旧工程字段名是 _proc。
        self._proc: subprocess.Popen | None = None
        self._weston_log_path: Path | None = None
        self._weston_stdout_handle = None
        self._runtime_dir: Path | None = None
        self._wayland_socket = f"cc-cu2-{os.getpid()}"
        self._sandbox_display: str | None = None
        self._host_window: str | None = None
        self._guard: HostInputGuard | None = None
        self._takeover: TakeoverControl | None = None
        self._button_log: Path | None = None
        self._lock = threading.RLock()
        self._start_error: str | None = None
        self._atexit_registered = False
        self._primary_app_claimed = False
        self._primary_app_pid: int | None = None
        self._primary_app_command: str | None = None
        self._capture_lock = threading.Lock()

    # ---------- 基本信息 ----------
    @property
    def mode(self) -> str:
        """Linux Weston 只有 isolated 模式；不存在 real 回落。"""
        return self._mode

    @property
    def sandbox_display(self) -> str:
        """内层 Xwayland 的 DISPLAY（未启动时为空串）。"""
        return self._sandbox_display or ""

    def host_display(self) -> str:
        """宿主真实 X11 DISPLAY，Weston 宿主窗口与按钮都用它。"""
        return self._host_display

    def _display_num(self) -> str:
        """内层 DISPLAY 的屏幕号（:12 -> "12"），供私有 AT-SPI 总线命名。"""
        if not self._sandbox_display:
            return ""
        return self._sandbox_display.lstrip(":").split(".")[0]

    def _x11_socket_path(self, display: str | None = None) -> str:
        disp = display or self._sandbox_display
        if not disp:
            return "/nonexistent/cc-cu2-display-unassigned"
        num = disp.lstrip(":").split(".")[0]
        return f"/tmp/.X11-unix/X{num}"

    def is_sandbox_up(self) -> bool:
        """Weston 与内层 Xwayland 是否都还活着。"""
        if self._weston_proc is None or self._weston_proc.poll() is not None:
            return False
        if not self._sandbox_display:
            return False
        return os.path.exists(self._x11_socket_path())

    def host_window(self) -> str | None:
        return self._host_window

    # ---------- 启动 ----------
    def start(self) -> dict:
        with self._lock:
            return self._start_locked()

    def ensure_started(self) -> dict:
        with self._lock:
            return self._start_locked()

    def _start_locked(self) -> dict:
        """真正的启动逻辑；调用方必须持有 `_lock`。

        设计原则：
          - 首次真正需要 Weston 时启动（惰性），避免仅仅打开 MCP 就弹窗；
          - 启动失败记录第一错误并在后续调用立即抛同一错误；
          - 启动后若 Weston 窗口意外消失，也不静默改用宿主；报错并让用户重启会话。
        """
        if self.is_sandbox_up():
            return self.describe()
        if self._start_error:
            raise SandboxUnavailableError(self._start_error)
        if self._weston_proc is not None:
            # 之前成功启动过，但进程/显示已消失：保持 fail-closed。
            self._start_error = (
                "Weston 窗口或内层 Xwayland 已退出。本会话不会回落到宿主桌面；"
                "请重新启动 MCP 会话。"
            )
            self._cleanup_after_failure()
            raise SandboxUnavailableError(self._start_error)

        try:
            self._validate_environment()
            self._start_weston()
            self._start_host_guard_and_button()
            # 私有总线的失败不阻断显示/输入：a11y 会如实报告不可用（死地址兜底）。
            try:
                if not self._start_at_spi_bus():
                    log.warning("私有 AT-SPI 总线未启动；本会话只剩 OCR/坐标通道")
            except Exception as exc:  # noqa: BLE001
                log.warning("私有 AT-SPI 总线启动异常：%s", exc)
            if not self._atexit_registered:
                atexit.register(self.stop)
                self._atexit_registered = True
            log.info("Weston 显示已就绪：host=%s inner=%s host_window=%s",
                     self._host_display, self._sandbox_display, self._host_window)
            return self.describe()
        except SandboxUnavailableError as exc:
            self._start_error = str(exc)
            self._cleanup_after_failure()
            raise
        except Exception as exc:  # noqa: BLE001
            self._start_error = f"Weston 窗口启动失败（不会回落到宿主桌面）：{exc}"
            self._cleanup_after_failure()
            log.exception("Weston 显示启动失败")
            raise SandboxUnavailableError(self._start_error) from exc

    def _validate_environment(self) -> None:
        """检查新工程依赖的外部程序与宿主 X11 连接。

        缺少 Weston/screenshooter/xdotool/xdpyinfo 时直接拒绝——不启动一种“看起来
        能用实际上没有截图/输入”的半残模式。
        """
        required = ("weston", "weston-screenshooter", "xdotool", "xdpyinfo", "xwininfo")
        missing = [name for name in required if not shutil.which(name)]
        if missing:
            raise SandboxUnavailableError(
                "缺少运行 Weston MCP 必需的系统依赖："
                + "、".join(missing)
                + "。请安装 weston、xdotool、x11-utils 后重启 MCP。"
            )
        if not self._host_display:
            raise SandboxUnavailableError("没有宿主 DISPLAY，无法创建 Weston 窗口。")
        probe = subprocess.run(
            ["xdpyinfo", "-display", self._host_display],
            capture_output=True, text=True, timeout=10, check=False,
        )
        if probe.returncode != 0:
            raise SandboxUnavailableError(
                f"Weston 宿主 X11 显示 {self._host_display} 不可连接："
                f"{(probe.stderr or probe.stdout).strip()[:500]}"
            )
        width, height = self._parse_screen(self._screen)
        if not (0 < width <= _MAX_SCREEN_SIDE and 0 < height <= _MAX_SCREEN_SIDE):
            raise SandboxUnavailableError(
                f"Weston 窗口尺寸非法：{self._screen!r}（应为 WxH，且不超过 {_MAX_SCREEN_SIDE}）"
            )

    @staticmethod
    def _parse_screen(text: str) -> tuple[int, int]:
        match = re.fullmatch(r"\s*(\d+)\s*[xX]\s*(\d+)\s*", text or "")
        if not match:
            return (0, 0)
        return int(match.group(1)), int(match.group(2))

    def _start_weston(self) -> None:
        """启动一个可见的 X11 后端 Weston（kiosk + Xwayland）。"""
        width, height = self._parse_screen(self._screen)
        self._runtime_dir = Path(tempfile.mkdtemp(prefix="cc-cu2-weston-"))
        os.chmod(self._runtime_dir, 0o700)
        self._weston_log_path = self._runtime_dir / "weston.log"
        self._button_log = self._runtime_dir / "takeover-button.log"
        host_before = self._host_weston_windows()

        env = dict(os.environ)
        env["DISPLAY"] = self._host_display
        env["XDG_RUNTIME_DIR"] = str(self._runtime_dir)
        env.pop("WAYLAND_DISPLAY", None)
        env.pop("AT_SPI_BUS_ADDRESS", None)
        # Weston 是系统二进制，不应加载冻结产物里的库（和原项目 env_for 同一条规则）。
        _strip_frozen_lib_path(env)
        # 不让宿主设置强制软件渲染；否则 Weston/Xwayland 的 GL 会被污染。
        for key in ("LIBGL_ALWAYS_SOFTWARE", "LIBGL_ALWAYS_INDIRECT"):
            env.pop(key, None)

        argv = [
            "weston",
            "--backend=x11-backend.so",
            "--renderer=gl",
            "--debug",
            "--no-config",
            "--shell", "kiosk",
            "--socket", self._wayland_socket,
            f"--width={width}",
            f"--height={height}",
            "--xwayland",
            "--log", str(self._weston_log_path),
        ]
        stdout_path = self._runtime_dir / "weston.stdout.log"
        self._weston_stdout_handle = stdout_path.open("w", encoding="utf-8")
        try:
            self._weston_proc = subprocess.Popen(
                argv,
                env=env,
                stdout=self._weston_stdout_handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            # AtSpibusMixin 用 _proc 判断“显示是否由本进程自起”；与 _weston_proc 同步。
            self._proc = self._weston_proc
        except OSError as exc:
            raise SandboxUnavailableError(f"启动 Weston 失败：{exc}") from exc

        display = self._wait_xwayland_display()
        self._sandbox_display = display
        self._wait_x_display(display)
        self._host_window = self._wait_host_window(host_before)
        log.info("Weston pid=%s host_window=%s inner=%s",
                 self._weston_proc.pid, self._host_window, display)

    def _wait_xwayland_display(self, timeout: float = 25.0) -> str:
        """从 Weston 日志等待 Xwayland 的显示号。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._weston_proc is not None and self._weston_proc.poll() is not None:
                raise SandboxUnavailableError(
                    f"Weston 提前退出（rc={self._weston_proc.returncode}）："
                    f"{self._weston_log_tail()}"
                )
            text = ""
            try:
                if self._weston_log_path:
                    text = self._weston_log_path.read_text(errors="replace")
            except OSError:
                pass
            match = re.search(r"xserver listening on display (:\d+)", text)
            if match:
                return match.group(1)
            time.sleep(0.15)
        raise SandboxUnavailableError(
            f"超时等待 Weston 的 Xwayland 显示号（{timeout:.0f}s）：{self._weston_log_tail()}"
        )

    def _wait_x_display(self, display: str, timeout: float = 15.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            proc = subprocess.run(
                ["xdpyinfo", "-display", display],
                capture_output=True, text=True, timeout=5, check=False,
            )
            if proc.returncode == 0:
                return
            time.sleep(0.15)
        raise SandboxUnavailableError(
            f"内层 Xwayland 显示 {display} 未就绪：{self._weston_log_tail()}"
        )

    def _wait_host_window(self, before: set[str], timeout: float = 15.0) -> str:
        """等待新出现的 Weston 宿主窗口（与启动前的窗口集合做差集）。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._weston_proc is not None and self._weston_proc.poll() is not None:
                raise SandboxUnavailableError(
                    f"Weston 提前退出：{self._weston_log_tail()}"
                )
            added = sorted(self._host_weston_windows() - before)
            if added:
                return added[0]
            time.sleep(0.15)
        raise SandboxUnavailableError(
            "等待 Weston 宿主窗口超时；请检查宿主 X11 窗口管理器是否正常。"
        )

    def _host_weston_windows(self) -> set[str]:
        """宿主 X11 上当前可见的 Weston 窗口 id 集合。"""
        env = dict(os.environ)
        env["DISPLAY"] = self._host_display
        proc = subprocess.run(
            ["xdotool", "search", "--onlyvisible", "--class", "weston"],
            env=env, capture_output=True, text=True, timeout=10, check=False,
        )
        return set(proc.stdout.split())

    def _weston_log_tail(self, limit: int = 3000) -> str:
        text_parts: list[str] = []
        paths = [self._weston_log_path]
        if self._runtime_dir is not None:
            paths.append(self._runtime_dir / "weston.stdout.log")
        for path in paths:
            if path is None:
                continue
            try:
                text_parts.append(path.read_text(errors="replace")[-limit:])
            except OSError:
                pass
        return "\n".join(p for p in text_parts if p).strip()

    # ---------- 宿主输入保护与接管图标栏 ----------
    def _start_host_guard_and_button(self) -> None:
        """立刻屏蔽宿主物理输入，再启动右侧接管图标栏进程。

        顺序很重要：必须先用输入形状和键盘抓取把 Weston 窗口屏蔽掉，再启动图标栏；
        否则在图标栏进程和 guard 对象都还没建好的窗口里，用户键鼠可能短暂进入。
        """
        if not self._host_window:
            raise SandboxUnavailableError("没有找到 Weston 宿主窗口，无法启用输入保护")
        try:
            self._guard = HostInputGuard(self._host_display, self._host_window)
        except Exception as exc:  # noqa: BLE001
            raise SandboxUnavailableError(f"建立宿主输入保护失败：{exc}") from exc
        if self._runtime_dir is None:
            raise SandboxUnavailableError("显示运行目录尚未建立")
        try:
            self._takeover = TakeoverControl(
                self._guard, self._host_display, self._host_window,
                self._runtime_dir,
                self._button_log or (self._runtime_dir / "takeover-button.log"),
            )
            self._takeover.start()
        except Exception as exc:  # noqa: BLE001
            raise SandboxUnavailableError(f"启动用户接管图标栏失败：{exc}") from exc

    def takeover_active(self) -> bool:
        return bool(self._guard is not None and self._guard.takeover)

    # ---------- 单主应用约束 ----------
    @property
    def single_primary_app(self) -> bool:
        """Linux Weston kiosk 每个会话只允许一个主应用。"""
        return True

    def primary_app_claimed(self) -> bool:
        return self._primary_app_claimed

    def mark_primary_app(self, pid: int, command: str) -> None:
        """记录唯一主应用；launch_app 成功后调用。"""
        with self._lock:
            self._primary_app_claimed = True
            self._primary_app_pid = int(pid)
            self._primary_app_command = command
            if self._takeover is not None:
                self._takeover.mark_app_started()

    # ---------- 截图：只截 Weston 合成器输出 ----------
    def capture_png(self, include_mouse: bool = False) -> bytes:
        """通过 weston-screenshooter 截取 Weston 内部画面，返回 PNG 字节。

        Xwayland 是 rootless 的，直接抓 X11 root 不会得到合成后的应用内容；唯一
        正确来源是 Weston 的截图协议。`--debug` 已打开，screenshooter 才能连接。

        include_mouse=False 时，临时把内层 Xwayland 各可见窗口的 cursor 设为透明，
        截图后恢复。见 core.display.cursor 的已知限制。
        """
        if not self.is_sandbox_up() or self._runtime_dir is None:
            raise SandboxUnavailableError("Weston 窗口尚未就绪，无法截图")
        env = dict(os.environ)
        env["XDG_RUNTIME_DIR"] = str(self._runtime_dir)
        env["WAYLAND_DISPLAY"] = self._wayland_socket
        env.pop("DISPLAY", None)
        env.pop("AT_SPI_BUS_ADDRESS", None)
        _strip_frozen_lib_path(env)
        work = Path(tempfile.mkdtemp(prefix="shot-", dir=self._runtime_dir))
        try:
            with self._capture_lock:
                if include_mouse:
                    result = self._run_screenshooter(env, work)
                else:
                    with BlankX11Cursors(self._sandbox_display or ""):
                        # 让 compositor 应用透明 cursor，再截图。
                        time.sleep(0.25)
                        result = self._run_screenshooter(env, work)
            images = sorted(work.glob("*.png"))
            if result.returncode != 0 or len(images) != 1:
                raise ComputerUseError(
                    f"Weston 截图失败：rc={result.returncode}；"
                    f"stdout={(result.stdout or '').strip()[:500]}；"
                    f"stderr={(result.stderr or '').strip()[:800]}；"
                    f"输出文件={[p.name for p in images]}"
                )
            data = images[0].read_bytes()
            if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ComputerUseError("Weston 截图输出不是合法 PNG")
            return data
        except (ComputerUseError, SandboxUnavailableError):
            raise
        except Exception as exc:  # noqa: BLE001
            raise ComputerUseError(f"Weston 截图失败：{exc}") from exc
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _run_screenshooter(self, env: dict[str, str], work: Path) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["weston-screenshooter"],
            env=env, cwd=work, capture_output=True, text=True,
            timeout=20, check=False,
        )

    # ---------- 失败清理 / 正常停止 ----------
    def _cleanup_after_failure(self) -> None:
        """启动失败后的兜底清理；不抛出，避免掩盖原始错误。"""
        self._close_takeover_and_guard()
        self._kill_atspi()
        self._terminate_weston()
        self._cleanup_runtime_dir()

    def _cleanup_runtime_dir(self) -> None:
        if self._runtime_dir is not None:
            shutil.rmtree(self._runtime_dir, ignore_errors=True)
        self._runtime_dir = None
        if self._weston_stdout_handle is not None:
            try:
                self._weston_stdout_handle.close()
            except OSError:
                pass
            self._weston_stdout_handle = None
        self._weston_log_path = None

    def _close_takeover_and_guard(self) -> None:
        takeover, self._takeover = self._takeover, None
        if takeover is not None:
            try:
                takeover.close()
            except Exception as exc:  # noqa: BLE001
                log.debug("关闭接管控制失败：%s", exc)
        guard, self._guard = self._guard, None
        if guard is not None:
            try:
                guard.close()
            except Exception as exc:  # noqa: BLE001
                log.debug("关闭输入保护失败：%s", exc)

    def _kill_atspi(self) -> None:
        proc = self._at_spi_proc
        registry = self._at_spi_registry
        directory = self._at_spi_dir
        self._at_spi_proc = self._at_spi_registry = None
        self._at_spi_dir = self._at_spi_bus = None
        try:
            self._kill_at_spi_procs(proc, registry, directory)
        except Exception as exc:  # noqa: BLE001
            log.debug("回收私有 AT-SPI 总线失败：%s", exc)

    def _terminate_weston(self) -> None:
        proc, self._weston_proc = self._weston_proc, None
        self._proc = None
        self._sandbox_display = None
        self._host_window = None
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                try:
                    proc.terminate()
                except (ProcessLookupError, PermissionError):
                    pass
            try:
                proc.wait(timeout=8)
            except Exception:  # noqa: BLE001
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    try:
                        proc.kill()
                    except (ProcessLookupError, PermissionError):
                        pass
                try:
                    proc.wait(timeout=3)
                except Exception:  # noqa: BLE001
                    pass

    def stop(self) -> None:
        """回收 Weston、按钮、输入保护器和私有 AT-SPI 总线；幂等。"""
        with self._lock:
            self._close_takeover_and_guard()
            self._kill_atspi()
            self._terminate_weston()
            self._cleanup_runtime_dir()
            self._start_error = None
            self._primary_app_claimed = False
            self._primary_app_pid = None
            self._primary_app_command = None
            self._weston_proc = None
            self._proc = None
            self._sandbox_display = None
            self._host_window = None
