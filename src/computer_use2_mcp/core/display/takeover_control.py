"""用户接管控制通道（MCP Server 侧）。

职责边界：
  - `HostInputGuard` 仍然住在本进程，负责真正屏蔽/恢复物理键鼠；
  - 本模块只开一个 Unix socket，让宿主机上的独立按钮进程可以读取状态并发送
    `toggle`；
  - 按钮进程与 MCP Server 分开后，即使 Weston 宿主窗口处于输入屏蔽状态，按钮
    这个宿主侧小窗口仍然是可点击的。

协议极简：一行一条，服务器先发 `state=0|1`；按钮发 `toggle`，服务器处理后
回复新的 `state`。按钮进程掉线不会影响输入屏蔽——遮蔽仍由本进程的 guard 保持。
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

from ...utils.logging import get_logger
from .host_guard import HostInputGuard

log = get_logger(__name__)


class TakeoverControl:
    """宿主侧按钮进程的启动、通信与回收。"""

    def __init__(
        self,
        guard: HostInputGuard,
        host_display: str,
        host_window: str,
        runtime_dir: Path,
        button_log: Path,
    ) -> None:
        self.guard = guard
        self.host_display = host_display
        self.host_window = str(host_window)
        self.runtime_dir = Path(runtime_dir)
        self.button_log = Path(button_log)
        self.socket_path = self.runtime_dir / "takeover.sock"
        self.app_started_path = self.runtime_dir / "app-started"
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._server: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None
        self._log_handle = None

    # ---------- 生命周期 ----------
    def start(self, timeout: float = 8.0) -> None:
        """启动监听线程和按钮进程，并等待按钮连上。

        先绑定 socket，再启动按钮，避免按钮连接时的竞态。按钮没有连上说明宿主
        侧 GUI 起不来；直接失败并向调用方报错，不把“没有开关”伪装成成功。
        """
        for stale in (self.socket_path, self.app_started_path):
            try:
                stale.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise RuntimeError(f"清理旧接管控制文件失败：{exc}") from exc

        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(self.socket_path))
        server.listen(4)
        server.settimeout(0.2)
        self._server = server
        self._thread = threading.Thread(
            target=self._serve, name="cc-cu2-takeover-control", daemon=True
        )
        self._thread.start()
        self._spawn_button()
        if not self._ready.wait(timeout):
            rc = self._proc.poll() if self._proc is not None else None
            tail = self._read_button_log()
            self.close()
            raise RuntimeError(
                "接管按钮未连接"
                + (f"（按钮进程退出码 {rc}）" if rc is not None else "")
                + (f"：{tail}" if tail else "")
            )

    def _spawn_button(self) -> None:
        """用同一个 Python 解释器启动按钮子进程（按钮只负责 GUI+协议）。"""
        self.button_log.parent.mkdir(parents=True, exist_ok=True)
        self._log_handle = self.button_log.open("w", encoding="utf-8")
        env = dict(os.environ)
        env["DISPLAY"] = self.host_display
        # 宿主侧 Tk 走 X11；不把沙箱里的 Wayland/a11y 环境带进按钮进程。
        env.pop("WAYLAND_DISPLAY", None)
        env.pop("AT_SPI_BUS_ADDRESS", None)
        argv = [
            sys.executable, "-m",
            "computer_use2_mcp.core.display.takeover_button",
            "--display", self.host_display,
            "--window", self.host_window,
            "--socket", str(self.socket_path),
            "--parent-pid", str(os.getpid()),
        ]
        try:
            self._proc = subprocess.Popen(
                argv,
                env=env,
                stdout=self._log_handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError:
            self._log_handle.close()
            self._log_handle = None
            raise

    def _serve(self) -> None:
        """接受按钮的一次长连接，并在其上处理状态查询/切换。"""
        assert self._server is not None
        while not self._stop.is_set():
            try:
                conn, _addr = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                try:
                    conn.settimeout(None)
                    self._send_state(conn)
                    self._ready.set()
                    reader = conn.makefile("r", encoding="utf-8", newline="\n")
                    try:
                        while not self._stop.is_set():
                            line = reader.readline()
                            if not line:
                                break
                            cmd = line.strip()
                            if cmd == "toggle":
                                with self.guard._lock:  # guard 自己有锁，这里只保证开关原子
                                    new_state = not self.guard.takeover
                                    self.guard.set_takeover(new_state)
                            # 无论切换还是查询，都把当前权威状态回给按钮。
                            self._send_state(conn)
                    finally:
                        reader.close()
                except (OSError, ValueError) as exc:
                    log.debug("接管按钮连接异常：%s", exc)
                             # 按钮断开后，guard 保持在上一次状态；不自动放开用户接管。

    def _send_state(self, conn: socket.socket) -> None:
        """把 guard 的权威状态发给按钮；按钮不自行持久化状态。"""
        state = 1 if self.guard.takeover else 0
        conn.sendall(f"state={state}\n".encode("utf-8"))

    def mark_app_started(self) -> None:
        """写一个标记文件，告诉图标栏主应用已经启动，可以开始采样窗口颜色了。

        Weston 刚起来时窗口里还没有应用内容，右侧采样会读到接近纯黑的空画面；
        如果图标栏这时就采样，用户会看到“窗口颜色→黑→窗口颜色”的闪烁。等
        launch_app 成功后由生命周调本方法，图标栏在那之前保持浅色默认配色。
        """
        try:
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
            self.app_started_path.write_text("1", encoding="utf-8")
        except OSError as exc:
            log.warning("写 app-started 标记失败：%s", exc)

    # ---------- 查询 / 回收 ----------
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _read_button_log(self) -> str:
        try:
            text = self.button_log.read_text(errors="replace")
        except OSError:
            return ""
        return text[-1200:].strip()

    def close(self) -> None:
        """停止按钮和监听线程；guard 的关闭由 DisplayManager 负责。幂等。"""
        self._stop.set()
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, 15)
            except (ProcessLookupError, PermissionError):
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
            try:
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                try:
                    os.killpg(proc.pid, 9)
                except (ProcessLookupError, PermissionError):
                    pass
                try:
                    proc.wait(timeout=2)
                except Exception:  # noqa: BLE001
                    pass
        server = self._server
        self._server = None
        if server is not None:
            try:
                server.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2)
        if self._log_handle is not None:
            try:
                self._log_handle.close()
            except OSError:
                pass
            self._log_handle = None
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
