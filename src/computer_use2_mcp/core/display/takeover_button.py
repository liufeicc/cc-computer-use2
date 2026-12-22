#!/usr/bin/env python3
"""用户接管图标栏（宿主侧独立进程）。

原先的“用户接管”是一个飘在 Weston 窗口左上角附近的浮动小按钮；现在改成贴在
Weston 宿主窗口右边缘的一列图标栏（右侧栏）：

  - 图标栏由独立的 Tk 进程绘制，但窗口会通过 X11 `XReparentWindow` **嵌入到 Weston
    宿主窗口内部**（成为它的子窗口、贴在右边缘），不再是一个置顶浮动窗口；宿主窗口
    的输入形状在关闭接管时放行最右侧图标栏那一条，因此图标仍可被真实鼠标点到；
  - 位置/高度跟随宿主窗口：贴在窗口右边缘，高度与宿主窗口内容区一致；
  - 图标栏顶部只有一个“用户接管”图标按钮：
        关闭（Agent 控制中）：浅色窗口=浅底深色人形，深色窗口=深底浅色人形；
        打开（用户在接管）：红底 + 白色人形；
    鼠标悬停时在图标栏左侧显示文字提示，点击发送 `toggle`；
  - 图标栏底色会从宿主窗口右侧采样**窗口颜色**：等主应用启动（`mark_primary_app` 写
    `app-started` 标记）后才开始采样，新颜色还要连续稳定约 8 秒才切换，避免应用启动
    瞬间空白 Weston / splash 画面造成“窗口颜色→黑/启动图→窗口颜色”闪烁；采样失败用
    浅色默认配色，不用纯黑；
  - 图标栏用 Tk Canvas 绘制，不依赖图片/图标文件，保持轻量。

按钮通过 Unix socket 与 MCP Server 里的控制线程通信：连接后先读一次当前
接管状态，每次点击发送 `toggle`，再把服务器返回的新状态同步到图标配色。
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

# 图标栏的底色不是写死的黑色，而是从 Weston 宿主窗口右侧采样“窗口颜色”：
# 采样只读取屏幕根窗口里图标栏左边一点点（仍在宿主窗口内）的像素，因此不会
# 读到图标栏自己。采样失败时退回浅色默认配色（也绝不用纯黑）。
try:
    from Xlib import X as x11_X
    from Xlib import display as x11_display
    from PIL import Image
    _COLOR_SAMPLE_AVAILABLE = True
except Exception:  # noqa: BLE001
    x11_X = None  # type: ignore[assignment]
    x11_display = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]
    _COLOR_SAMPLE_AVAILABLE = False


from .constants import TAKEOVER_RAIL_WIDTH

# ---------- 图标栏造型常量（像素） ----------
RAIL_WIDTH = TAKEOVER_RAIL_WIDTH
RAIL_TOP_PADDING = 10
ICON_SIZE = 36
ICON_RADIUS = 10
COLOR_SAMPLE_INTERVAL = 1.5
COLOR_SAMPLE_INSET = 12
COLOR_SAMPLE_WIDTH = 3
COLOR_CHANGE_THRESHOLD = 24
APP_STARTED_MARKER = "app-started"
APP_COLOR_SETTLE_SECONDS = 3.0
# 新颜色要连续稳定这么久才切换：应用启动时的空白 Weston、splash 画面都可能
# 是另一种颜色，立刻跟随会变成“窗口颜色→黑/启动图→窗口颜色”的闪烁。
COLOR_STABLE_SECONDS = 8.0
# 初始默认按浅色窗口配色（采样到真正的窗口颜色后会立刻替换）；避免启动瞬间黑条。
DEFAULT_WINDOW_RGB = (243, 244, 246)


def _hex(color: tuple[int, int, int]) -> str:
    """把 RGB 三元组转成 Tk 认识的 `#rrggbb`。"""
    red, green, blue = (max(0, min(255, int(part))) for part in color)
    return f"#{red:02x}{green:02x}{blue:02x}"


def _rgb(value: str) -> tuple[int, int, int]:
    """解析 `#rrggbb`（测试/调试用）。"""
    text = value.lstrip("#")
    return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))


def _mix(
    left: tuple[int, int, int], right: tuple[int, int, int], ratio: float
) -> tuple[int, int, int]:
    """按比例混合两个 RGB 颜色（ratio=0 取 left，1 取 right）。"""
    return tuple(
        round(left[index] * (1.0 - ratio) + right[index] * ratio)
        for index in range(3)
    )  # type: ignore[return-value]


def _luminance(color: tuple[int, int, int]) -> float:
    """感知亮度（0~255），用来决定浅色/深色窗口上的按钮和图标配色。"""
    red, green, blue = color
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _palette_for_rgb(rgb: tuple[int, int, int]) -> dict[str, str]:
    """根据窗口颜色生成整套图标栏配色（栏底色、图标按钮、提示文字）。"""
    base = tuple(max(0, min(255, int(part))) for part in rgb)
    # 极端黑（例如 Weston 还没显示应用时的空画面）往上提一点，避免出现纯黑栏。
    if _luminance(base) < 20:
        base = (26, 26, 26)
    palette: dict[str, str] = {
        "rail_bg": _hex(base),
        "button_on_bg": "#b91c1c",
        "button_on_hover": "#991b1b",
        "button_on_border": "#fca5a5",
        "icon_on": "#ffffff",
    }
    if _luminance(base) >= 128:
        # 浅色窗口（如 DBeaver 默认主题）：白色图标按钮 + 深灰图标 + 深色分隔线。
        palette.update({
            "rail_border": _hex(_mix(base, (0, 0, 0), 0.18)),
            "button_off_bg": _hex(_mix(base, (255, 255, 255), 0.55)),
            "button_off_hover": _hex(_mix(base, (255, 255, 255), 0.8)),
            "button_off_border": _hex(_mix(base, (0, 0, 0), 0.22)),
            "icon_off": _hex(_mix(base, (0, 0, 0), 0.64)),
            "tooltip_bg": _hex(_mix(base, (255, 255, 255), 0.68)),
            "tooltip_fg": _hex(_mix(base, (0, 0, 0), 0.82)),
        })
    else:
        # 深色窗口：比窗口略亮一点的深色栏 + 浅色图标。
        palette.update({
            "rail_border": _hex(_mix(base, (255, 255, 255), 0.16)),
            "button_off_bg": _hex(_mix(base, (255, 255, 255), 0.10)),
            "button_off_hover": _hex(_mix(base, (255, 255, 255), 0.18)),
            "button_off_border": _hex(_mix(base, (255, 255, 255), 0.22)),
            "icon_off": _hex(_mix(base, (255, 255, 255), 0.82)),
            "tooltip_bg": _hex(_mix(base, (255, 255, 255), 0.12)),
            "tooltip_fg": _hex(_mix(base, (255, 255, 255), 0.92)),
        })
    return palette


DEFAULT_PALETTE = _palette_for_rgb(DEFAULT_WINDOW_RGB)


def rail_geometry(
    host_x: int, host_y: int, host_w: int, host_h: int, rail_width: int = RAIL_WIDTH
) -> tuple[int, int, int, int]:
    """计算图标栏窗口应放置的位置和尺寸（宿主 X11 绝对坐标）。

    图标栏贴在 Weston 宿主窗口的右边缘内侧、与内容区同高；宿主窗口比图标栏
    还窄时收缩到宿主窗口宽度，避免跑到窗口外面。

    Args:
        host_x: 宿主窗口内容区左上角 X。
        host_y: 宿主窗口内容区左上角 Y。
        host_w: 宿主窗口内容区宽度。
        host_h: 宿主窗口内容区高度。
        rail_width: 期望的图标栏宽度。

    Returns:
        `(x, y, width, height)`，可直接喂给 Tk 的 geometry 字符串。
    """
    width = max(1, min(int(rail_width), int(host_w)))
    height = max(1, int(host_h))
    x = int(host_x) + max(0, int(host_w) - width)
    y = int(host_y)
    return (x, y, width, height)


class TakeoverRailUI:
    """右侧图标栏窗口：画图标、跟随宿主窗口、点击切换接管状态。"""

    def __init__(self, args: argparse.Namespace) -> None:
        self.window_id = str(args.window)
        self.parent_pid = int(args.parent_pid)
        self.display = args.display
        self.runtime_dir = os.path.dirname(os.path.abspath(args.socket))
        self.env = dict(os.environ)
        self.env["DISPLAY"] = self.display
        self.env.pop("WAYLAND_DISPLAY", None)
        self.env.pop("AT_SPI_BUS_ADDRESS", None)
        self.sock: socket.socket | None = None
        self.rfile = None
        self.root: tk.Tk | None = None
        self.canvas: tk.Canvas | None = None
        self._tooltip: tk.Toplevel | None = None
        self._tooltip_label: tk.Label | None = None
        self.state = False
        self._hover = False
        self._icon_box = (0.0, 0.0, 0.0, 0.0)
        self._rail_size = (RAIL_WIDTH, 120)
        self._last_geometry: str | None = None
        self._embedded = False
        self._embed_attempted = False
        self._embed_window_id: int | None = None
        self._last_parent_check = 0.0
        self._last_geom_check = 0.0
        self._last_color_check = time.monotonic()
        self._app_ready_at: float | None = None
        self._candidate_rgb: tuple[int, int, int] | None = None
        self._candidate_since = 0.0
        self._pos = (0, 0)
        self._host_rect: tuple[int, int, int, int] | None = None
        self._palette = dict(DEFAULT_PALETTE)
        self._sampled_rgb: tuple[int, int, int] | None = None
        self._xdisplay = None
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

    def _colors(self) -> tuple[str, str, str]:
        """返回（按钮底色、人形图标颜色、按钮描边颜色）。"""
        palette = self._palette
        if self.state:
            return (
                palette["button_on_hover" if self._hover else "button_on_bg"],
                palette["icon_on"],
                palette["button_on_border"],
            )
        return (
            palette["button_off_hover" if self._hover else "button_off_bg"],
            palette["icon_off"],
            palette["button_off_border"],
        )

    def _build_ui(self) -> None:
        self.root = tk.Tk()
        self.root.title("用户接管")
        # 无窗口装饰、不占任务栏；先隐藏，等尝试嵌进 Weston 宿主窗口（失败再退回浮动）。
        self.root.overrideredirect(True)
        self.root.resizable(False, False)
        self.root.configure(bg=self._palette["rail_bg"])
        self.canvas = tk.Canvas(
            self.root,
            width=RAIL_WIDTH,
            height=120,
            bg=self._palette["rail_bg"],
            highlightthickness=0,
            borderwidth=0,
            takefocus=0,
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _event: self._render())
        self.canvas.bind("<Button-1>", self._on_pointer_click)
        self.canvas.bind("<Motion>", self._on_pointer_motion)
        self.canvas.bind("<Leave>", self._on_pointer_leave)
        self.root.after(100, self._pulse)
        self.root.withdraw()
        self._render()

    def _rounded_rect(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        radius: float,
        **kwargs: object,
    ) -> int:
        """在 Canvas 上画一个圆角矩形（用 smooth polygon 近似）。"""
        assert self.canvas is not None
        points = [
            x1 + radius, y1,
            x2 - radius, y1,
            x2, y1,
            x2, y1 + radius,
            x2, y2 - radius,
            x2, y2,
            x2 - radius, y2,
            x1 + radius, y2,
            x1, y2,
            x1, y2 - radius,
            x1, y1 + radius,
            x1, y1,
        ]
        return int(self.canvas.create_polygon(points, smooth=True, **kwargs))

    def _draw_person_icon(self, cx: float, top: float, color: str) -> None:
        """画“用户接管”的人形图标：圆头 + 半圆肩膀。"""
        assert self.canvas is not None
        head_radius = 4.5
        head_cy = top + 11
        self.canvas.create_oval(
            cx - head_radius,
            head_cy - head_radius,
            cx + head_radius,
            head_cy + head_radius,
            outline=color,
            width=2,
        )
        self.canvas.create_arc(
            cx - 9,
            top + 18,
            cx + 9,
            top + 36,
            start=0,
            extent=180,
            style="arc",
            outline=color,
            width=2,
        )

    def _render(self) -> None:
        """重画整个图标栏（窗口尺寸变化、悬停、状态切换时调用）。"""
        if self.canvas is None:
            return
        canvas = self.canvas
        canvas.delete("all")
        width = canvas.winfo_width()
        height = canvas.winfo_height()
        if not isinstance(width, int) or width <= 1:
            width = self._rail_size[0]
        if not isinstance(height, int) or height <= 1:
            height = self._rail_size[1]
        canvas.create_rectangle(
            0, 0, width, height, fill=self._palette["rail_bg"], outline=""
        )
        canvas.create_line(
            0, 0, 0, height, fill=self._palette["rail_border"], width=1
        )
        x1 = (width - ICON_SIZE) / 2
        y1 = float(RAIL_TOP_PADDING)
        x2 = x1 + ICON_SIZE
        y2 = y1 + ICON_SIZE
        self._icon_box = (x1, y1, x2, y2)
        bg, icon, outline = self._colors()
        self._rounded_rect(
            x1, y1, x2, y2, ICON_RADIUS, fill=bg, outline=outline, width=1
        )
        self._draw_person_icon((x1 + x2) / 2, y1, icon)

    # ---------- 指针 / 提示 ----------
    def _inside_icon(self, x: float, y: float) -> bool:
        x1, y1, x2, y2 = self._icon_box
        return x1 <= x <= x2 and y1 <= y <= y2

    def _on_pointer_click(self, event: tk.Event) -> None:
        if self._inside_icon(event.x, event.y):
            self._on_click()

    def _on_pointer_motion(self, event: tk.Event) -> None:
        inside = self._inside_icon(event.x, event.y)
        if self.canvas is not None:
            self.canvas.configure(cursor="hand2" if inside else "")
        if inside == self._hover:
            if inside:
                self._position_tooltip()
            return
        self._hover = inside
        self._render()
        if inside:
            self._show_tooltip()
        else:
            self._hide_tooltip()

    def _on_pointer_leave(self, _event: tk.Event) -> None:
        if self.canvas is not None:
            self.canvas.configure(cursor="")
        if self._hover is False and self._tooltip is None:
            return
        self._hover = False
        self._hide_tooltip()
        self._render()

    def _ensure_tooltip(self) -> None:
        if self._tooltip is not None or self.root is None:
            return
        tip = tk.Toplevel(self.root)
        tip.overrideredirect(True)
        tip.attributes("-topmost", True)
        tip.configure(bg=self._palette["tooltip_bg"])
        label = tk.Label(
            tip,
            text="",
            bg=self._palette["tooltip_bg"],
            fg=self._palette["tooltip_fg"],
            padx=9,
            pady=5,
            font=("Sans", 9),
            justify="left",
            borderwidth=1,
            relief="solid",
        )
        label.pack()
        tip.withdraw()
        self._tooltip = tip
        self._tooltip_label = label

    def _style_tooltip(self) -> None:
        """把提示窗口配色同步成当前窗口颜色。"""
        if self._tooltip is not None:
            self._tooltip.configure(bg=self._palette["tooltip_bg"])
        if self._tooltip_label is not None:
            self._tooltip_label.configure(
                bg=self._palette["tooltip_bg"], fg=self._palette["tooltip_fg"]
            )

    def _show_tooltip(self) -> None:
        if self.root is None or self._hover is not True:
            return
        self._ensure_tooltip()
        if self._tooltip is None or self._tooltip_label is None:
            return
        self._style_tooltip()
        self._tooltip_label.configure(text=self._label() + "\n点击切换")
        self._tooltip.deiconify()
        self._position_tooltip()

    def _position_tooltip(self) -> None:
        if self._tooltip is None or self.root is None:
            return
        self._tooltip.update_idletasks()
        tip_w = self._tooltip.winfo_reqwidth()
        x = self.root.winfo_rootx() - tip_w - 8
        if x < 0:
            x = self.root.winfo_rootx() + self.root.winfo_width() + 8
        y = self.root.winfo_rooty() + RAIL_TOP_PADDING + 4
        self._tooltip.geometry(f"+{x}+{y}")

    def _hide_tooltip(self) -> None:
        if self._tooltip is None:
            return
        try:
            self._tooltip.withdraw()
        except Exception:  # noqa: BLE001
            pass

    # ---------- 窗口颜色采样 ----------
    def _ensure_xdisplay(self) -> object | None:
        """懒打开第二个 X11 连接（读根窗口像素用），失败就退回默认配色。"""
        if not _COLOR_SAMPLE_AVAILABLE or x11_display is None:
            return None
        if self._xdisplay is not None:
            return self._xdisplay
        try:
            self._xdisplay = x11_display.Display(self.display)
        except Exception:  # noqa: BLE001
            self._xdisplay = None
        return self._xdisplay

    def _sample_window_color(self) -> tuple[int, int, int] | None:
        """从宿主屏幕采样图标栏左侧一条竖带的颜色。

        采样位置在图标栏左边一点点（仍在 Weston 宿主窗口内容区内），因此不会
        读到图标栏自己；对竖带取逐通道中位数，避免文字/图片等局部内容干扰。
        """
        if self._host_rect is None or Image is None or x11_X is None:
            return None
        dpy = self._ensure_xdisplay()
        if dpy is None:
            return None
        hx, hy, hw, hh = self._host_rect
        if hw - self._rail_size[0] < 8:
            return None
        sample_x = max(hx, hx + hw - self._rail_size[0] - COLOR_SAMPLE_INSET)
        try:
            root = dpy.screen().root
            root_geom = root.get_geometry()
            sample_h = min(hh, root_geom.height - hy)
            if sample_h <= 0 or sample_x + COLOR_SAMPLE_WIDTH > root_geom.width:
                return None
            raw = root.get_image(
                sample_x, hy, COLOR_SAMPLE_WIDTH, sample_h,
                x11_X.ZPixmap, 0xffffffff,
            )
            image = Image.frombytes(
                "RGB", (COLOR_SAMPLE_WIDTH, sample_h), raw.data, "raw", "BGRX"
            )
            step = max(1, sample_h // 64)
            pixels = [
                image.getpixel((x, y))
                for y in range(0, sample_h, step)
                for x in range(COLOR_SAMPLE_WIDTH)
            ]
        except Exception:  # noqa: BLE001
            return None
        if not pixels:
            return None
        reds = sorted(pixel[0] for pixel in pixels)
        greens = sorted(pixel[1] for pixel in pixels)
        blues = sorted(pixel[2] for pixel in pixels)
        middle = len(pixels) // 2
        return (reds[middle], greens[middle], blues[middle])

    def _refresh_palette(self, now: float | None = None) -> None:
        """采样窗口颜色；同一颜色连续稳定足够久才切换，避免启动画面闪烁。"""
        rgb = self._sample_window_color()
        if rgb is None:
            return
        if self._sampled_rgb is not None:
            same_as_current = max(
                abs(rgb[index] - self._sampled_rgb[index]) for index in range(3)
            ) < COLOR_CHANGE_THRESHOLD
            if same_as_current:
                self._candidate_rgb = None
                return
        current_time = time.monotonic() if now is None else now
        if self._candidate_rgb is None:
            self._candidate_rgb = rgb
            self._candidate_since = current_time
            return
        candidate_difference = max(
            abs(rgb[index] - self._candidate_rgb[index]) for index in range(3)
        )
        if candidate_difference >= COLOR_CHANGE_THRESHOLD:
            self._candidate_rgb = rgb
            self._candidate_since = current_time
            return
        if current_time - self._candidate_since < COLOR_STABLE_SECONDS:
            return
        self._sampled_rgb = rgb
        self._candidate_rgb = None
        self._palette = _palette_for_rgb(rgb)
        self._render()
        if self._tooltip is not None and self._tooltip_label is not None:
            self._style_tooltip()

    # ---------- 点击切换 ----------
    def _on_click(self) -> None:
        if not self._send("toggle"):
            self._close()
            return
        self._render()
        if self._hover is True:
            self._show_tooltip()

    # ---------- 跟随宿主窗口 ----------
    def _host_geometry(self) -> tuple[int, int, int, int] | None:
        """查询 Weston 宿主窗口内容区的绝对几何（宿主 X11 坐标）。

        不用 `xdotool getwindowgeometry`：不同的窗口管理器下它给小窗口的相对坐标会
        带上宿主装饰层的偏移，图标栏因此会落进应用内容区域。`xwininfo` 的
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

    def _show_floating(self) -> None:
        """嵌入失败时的兜底：恢复成原先的置顶浮动窗口。"""
        self._embedded = False
        if self.root is None:
            return
        self.root.attributes("-alpha", 1.0)
        self.root.attributes("-topmost", True)
        if self.root.state() == "withdrawn":
            self.root.deiconify()

    def _ensure_embedded(self, hx: int, hy: int, hw: int, hh: int) -> None:
        """尝试把图标栏窗口嵌进 Weston 宿主窗口右侧，使其成为窗口的一部分。

        原先的图标栏是独立置顶浮动窗口；嵌成宿主窗口的子窗口后，它不再出现在
        窗口列表里，也不会浮在其他窗口之上，视觉上就是 Weston 窗口内部的右侧栏。
        宿主窗口是 GL 窗口，用 X11 `XReparentWindow` 把 Tk 子窗口挂进去；
        嵌入失败（Xlib 不可用、窗口已失效等）才退回浮动窗口。
        """
        if self._embed_attempted or self.root is None:
            return
        self._embed_attempted = True
        dpy = self._ensure_xdisplay()
        if dpy is None or x11_X is None:
            self._show_floating()
            return
        try:
            host = dpy.create_resource_object('window', int(self.window_id, 0))
            host.get_attributes()  # 宿主窗口必须真实存在
            width = max(1, min(RAIL_WIDTH, hw))
            height = max(1, hh)
            # Tk 的顶层窗口有两层：winfo_id() 是内容窗口，真正交给窗口管理器的
            # 外层包装窗口是它的 X11 parent。必须移动包装窗口，否则会留下一个小
            # 的空白 Tk 顶层窗口；这里先把窗口用全透明 + 屏幕外的方式映射出来，
            # 拿到包装窗口 id 后整体挂进 Weston 宿主窗口。
            self.root.attributes("-alpha", 0.0)
            self.root.geometry("+20000+20000")
            self.root.deiconify()
            self.root.update_idletasks()
            inner = dpy.create_resource_object('window', self.root.winfo_id())
            wrapper_id = inner.query_tree().parent.id
            if wrapper_id == dpy.screen().root.id:
                wrapper_id = inner.id  # 没有包装窗口时的兜底
            wrapper = dpy.create_resource_object('window', wrapper_id)
            wrapper.reparent(host, max(0, hw - width), 0)
            wrapper.configure(
                x=max(0, hw - width), y=0, width=width, height=height, border_width=0
            )
            wrapper.map()
            dpy.sync()
            self.root.attributes("-alpha", 1.0)
            self.root.update_idletasks()
            self.root.attributes("-topmost", False)
            self._embed_window_id = wrapper_id
            self._embedded = True
            self._last_geometry = None
        except Exception:  # noqa: BLE001
            self._embedded = False
            self._show_floating()

    def _place(self, hx: int, hy: int, hw: int, hh: int) -> None:
        """把图标栏贴到宿主窗口右侧；尺寸变化时重画 Canvas。"""
        if self.root is None:
            return
        x, y, width, height = rail_geometry(hx, hy, hw, hh)
        self._host_rect = (hx, hy, hw, hh)
        self._rail_size = (width, height)
        self._pos = (x, y)
        if self._embedded:
            geometry = f"{width}x{height}+{max(0, hw - width)}+0"
            if geometry != self._last_geometry:
                self._last_geometry = geometry
                dpy = self._ensure_xdisplay()
                if dpy is not None and self._embed_window_id is not None:
                    try:
                        child = dpy.create_resource_object('window', self._embed_window_id)
                        child.configure(
                            x=max(0, hw - width), y=0, width=width, height=height,
                            border_width=0,
                        )
                        dpy.sync()
                    except Exception:  # noqa: BLE001
                        pass
        else:
            geometry = f"{width}x{height}+{x}+{y}"
            if geometry != self._last_geometry:
                self._last_geometry = geometry
                self.root.geometry(geometry)
        if self._tooltip is not None and self._hover:
            self._position_tooltip()

    def _refresh_geometry(self) -> None:
        """立即重新定位一次；正常周期路径由 _pulse 调用 _place。"""
        if self.root is None:
            return
        geom = self._host_geometry()
        if geom is None:
            self._close()
            return
        if not self._embed_attempted:
            self._ensure_embedded(*geom)
        self._place(*geom)

    def _pulse(self) -> None:
        """周期性检查父进程和窗口几何，并保持图标栏置顶。"""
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
        if self._app_ready_at is None:
            marker = os.path.join(self.runtime_dir, APP_STARTED_MARKER)
            if os.path.exists(marker):
                self._app_ready_at = now
        if (
            self._app_ready_at is not None
            and now - self._app_ready_at >= APP_COLOR_SETTLE_SECONDS
            and now - self._last_color_check >= COLOR_SAMPLE_INTERVAL
        ):
            self._last_color_check = now
            self._refresh_palette()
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
        if self._tooltip is not None:
            try:
                self._tooltip.destroy()
            except Exception:  # noqa: BLE001
                pass
            self._tooltip = None
            self._tooltip_label = None
        if self._xdisplay is not None:
            try:
                self._xdisplay.close()
            except Exception:  # noqa: BLE001
                pass
            self._xdisplay = None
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
        app = TakeoverRailUI(args)
    except Exception as exc:  # noqa: BLE001
        print(f"takeover_button: 启动失败：{exc}", file=sys.stderr)
        return 3
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
