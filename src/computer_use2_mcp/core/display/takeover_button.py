#!/usr/bin/env python3
"""用户接管按钮（宿主侧独立进程）。

按钮不嵌在 Weston 内容里，也不嵌入 GNOME Shell 的原生标题栏；它作为单独的
X11 窗口贴在 Weston 宿主窗口左上方。这样即使用户接管关闭、Weston 宿主窗口的
输入形状被屏蔽，这个按钮本身仍然可以被真实鼠标点到。

按钮通过 Unix socket 与 MCP Server 里的控制线程通信：连接后先读一次当前
接管状态，每次点击发送 `toggle`，再把服务器返回的新状态显示在按钮上。
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time

try:
    import tkinter as tk
except Exception as exc:  # noqa: BLE001
    print(f"takeover_button: 无法导入 tkinter：{exc}", file=sys.stderr)
    raise SystemExit(2) from exc


class ButtonUI:
    """一个只负责显示和切换接管状态的小窗口。"""

    def __init__(self, args: argparse.Namespace) -> None:
        self.window_id = str(args.window)
        self.parent_pid = int(args.parent_pid)
        self.display = args.display
        self.env = dict(os.environ)
        self.env["DISPLAY"] = self.display
        self.env.pop("WAYLAND_DISPLAY", None)
        self.env.pop("AT_SPI_BUS_ADDRESS", None)
        self.sock: socket.socket | None = None
        self.rfile = None
        self.root: tk.Tk | None = None
        self.button: tk.Button | None = None
        self.state = False
        self._last_parent_check = 0.0
        self._last_geom_check = 0.0
        self._pos = (0, 0)
        self._connect(args.socket)
        self._build_ui()
        self._refresh_geometry()

    # ---------- socket ----------
    def _connect(self, path: str) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5.0)
        deadline = time.monotonic() + 8.0
        while True:
            try:
                self.sock.connect(path)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        self.sock.settimeout(None)
        self.rfile = self.sock.makefile("r", encoding="utf-8", newline="\n")
        line = self.rfile.readline()
        if not line.startswith("state="):
            raise RuntimeError(f"接管控制通道状态异常：{line!r}")
        self.state = line.strip().endswith("1")

    def _send(self, command: str) -> bool:
        """发送一条命令并读取确认；任何错误都返回 False，让 UI 退出。"""
        if self.sock is None or self.rfile is None:
            return False
        try:
            self.sock.sendall((command + "\n").encode("utf-8"))
            line = self.rfile.readline()
            if not line:
                return False
            if not line.startswith("state="):
                return False
            self.state = line.strip().endswith("1")
            return True
        except OSError:
            return False

    # ---------- UI ----------
    def _label(self) -> str:
        return "用户接管：开" if self.state else "用户接管：关"

    def _style(self) -> dict:
        if self.state:
            return {"bg": "#b91c1c", "activebackground": "#991b1b", "fg": "white",
                    "activeforeground": "white"}
        return {"bg": "#374151", "activebackground": "#4b5563", "fg": "white",
                "activeforeground": "white"}

    def _build_ui(self) -> None:
        self.root = tk.Tk()
        self.root.title("用户接管")
        # 不交给窗口管理器做装饰，也不占任务栏；保持浮在 Weston 窗口附近。
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.resizable(False, False)
        style = self._style()
        self.button = tk.Button(
            self.root,
            text=self._label(),
            command=self._on_click,
            takefocus=0,
            relief="raised",
            borderwidth=1,
            padx=8,
            pady=3,
            font=("Sans", 10),
            **style,
        )
        self.button.pack()
        self.root.after(100, self._pulse)

    def _on_click(self) -> None:
        if not self._send("toggle"):
            self._close()
            return
        if self.button is not None:
            self.button.configure(text=self._label(), **self._style())

    def _host_geometry(self) -> tuple[int, int, int, int] | None:
        """查询 Weston 宿主窗口内容区的绝对几何（宿主 X11 坐标）。

        不用 `xdotool getwindowgeometry`：不同的窗口管理器下它给小窗口的相对坐标会
        带上宿主装饰层的偏移，按钮因此会落进应用内容区域。`xwininfo` 的
        Absolute upper-left X/Y 直接给出 client 在宿主屏幕上的绝对位置。
        """
        try:
            proc = subprocess.run(
                ["xwininfo", "-id", self.window_id],
                env=self.env, capture_output=True, text=True, timeout=3.0,
            )
            if proc.returncode != 0:
                return None
            vals: dict[str, int] = {}
            for line in proc.stdout.splitlines():
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                key = key.strip()
                if key not in ("Absolute upper-left X", "Absolute upper-left Y",
                               "Width", "Height"):
                    continue
                try:
                    vals[key] = int(value.strip())
                except ValueError:
                    pass
            if len(vals) != 4:
                return None
            return (vals["Absolute upper-left X"], vals["Absolute upper-left Y"],
                    vals["Width"], vals["Height"])
        except Exception:  # noqa: BLE001
            return None

    def _place(self, hx: int, hy: int, hw: int, hh: int) -> None:
        """把按钮放到宿主窗口上方的标题栏区域；上方无空间时退到内容区左上角。"""
        if self.root is None or self.button is None:
            return
        self.root.update_idletasks()
        bw = self.button.winfo_reqwidth()
        bh = self.button.winfo_reqheight()
        bx = hx + 6
        by = hy - bh - 4
        if by < 0:
            by = hy + 6
        self._pos = (bx, by)
        self.root.geometry(f"+{bx}+{by}")

    def _refresh_geometry(self) -> None:
        """立即重新定位一次；正常周期路径由 _pulse 调用 _place。"""
        if self.root is None or self.button is None:
            return
        geom = self._host_geometry()
        if geom is None:
            self._close()
            return
        self._place(*geom)

    def _pulse(self) -> None:
        """周期性检查父进程和窗口几何，并保持按钮置顶。"""
        if self.root is None:
            return
        now = time.monotonic()
        if now - self._last_parent_check > 1.0:
            self._last_parent_check = now
            if os.getppid() != self.parent_pid:
                self._close()
                return
        if now - self._last_geom_check > 0.4:
            self._last_geom_check = now
            geom = self._host_geometry()
            if geom is None:
                self._close()
                return
            self._place(*geom)
        self.root.after(250, self._pulse)

    def _close(self) -> None:
        try:
            if self.rfile is not None:
                self.rfile.close()
        except Exception:  # noqa: BLE001
            pass
        self.rfile = None
        try:
            if self.sock is not None:
                self.sock.close()
        except Exception:  # noqa: BLE001
            pass
        self.sock = None
        if self.root is not None:
            try:
                self.root.destroy()
            except Exception:  # noqa: BLE001
                pass
            self.root = None

    def run(self) -> None:
        if self.root is not None:
            self.root.mainloop()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--display", required=True)
    parser.add_argument("--window", required=True)
    parser.add_argument("--socket", required=True)
    parser.add_argument("--parent-pid", required=True, type=int)
    args = parser.parse_args()
    try:
        app = ButtonUI(args)
    except Exception as exc:  # noqa: BLE001
        print(f"takeover_button: 启动失败：{exc}", file=sys.stderr)
        return 3
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
