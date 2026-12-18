"""截图期间隐藏内层 Xwayland 光标的辅助工具。

Weston 的 screenshooter 截图会包含 compositor 光标；它本身没有“是否带光标”的
参数。需要不带光标的截图（OCR、点击预览或显式 `include_mouse=False`）时，临时
给内层 Xwayland 的可见窗口设置透明光标，让 Weston 不画指针；截完立即恢复。

实现选择：
  - 用 python-xlib 遍历 X11 窗口树，找出所有可见窗口；
  - 用 ctypes 直接调用 libX11 的 DefineCursor/UndefineCursor（与演示工程同一套
    验证过的做法，不要求额外编译）。

⚠️ 恢复使用 `XUndefineCursor`，即假设目标窗口没有自定义 cursor。真实应用可能
在文本控件上设置 I 形光标；本工具会把它恢复成父窗口/默认光标，而不是恢复原值
（X11 没有公开的“读取窗口当前 cursor”接口）。这是已知限制；对普通对话框/应用
的主要目的（把光标从截图里去掉）是有效的。
"""
from __future__ import annotations

import ctypes
import time

from ...utils.logging import get_logger

log = get_logger(__name__)

_X11 = None
_LIB_READY = False


class _XColor(ctypes.Structure):
    _fields_ = [
        ("pixel", ctypes.c_ulong),
        ("red", ctypes.c_ushort),
        ("green", ctypes.c_ushort),
        ("blue", ctypes.c_ushort),
        ("flags", ctypes.c_ubyte),
        ("pad", ctypes.c_ubyte),
    ]


def _load_xlib() -> None:
    global _X11, _LIB_READY
    if _LIB_READY:
        return
    x11 = ctypes.CDLL("libX11.so.6")
    c_void_p = ctypes.c_void_p
    c_ulong = ctypes.c_ulong
    c_uint = ctypes.c_uint
    c_int = ctypes.c_int
    c_char_p = ctypes.c_char_p
    x11.XOpenDisplay.argtypes = [c_char_p]
    x11.XOpenDisplay.restype = c_void_p
    x11.XCloseDisplay.argtypes = [c_void_p]
    x11.XDefaultRootWindow.argtypes = [c_void_p]
    x11.XDefaultRootWindow.restype = c_ulong
    x11.XCreateBitmapFromData.argtypes = [c_void_p, c_ulong, c_char_p, c_uint, c_uint]
    x11.XCreateBitmapFromData.restype = c_ulong
    x11.XCreatePixmapCursor.argtypes = [
        c_void_p, c_ulong, c_ulong, ctypes.POINTER(_XColor), ctypes.POINTER(_XColor),
        c_uint, c_uint,
    ]
    x11.XCreatePixmapCursor.restype = c_ulong
    x11.XDefineCursor.argtypes = [c_void_p, c_ulong, c_ulong]
    x11.XUndefineCursor.argtypes = [c_void_p, c_ulong]
    x11.XFreeCursor.argtypes = [c_void_p, c_ulong]
    x11.XFreePixmap.argtypes = [c_void_p, c_ulong]
    x11.XFlush.argtypes = [c_void_p]
    x11.XSync.argtypes = [c_void_p, c_int]
    _X11 = x11
    _LIB_READY = True


def visible_window_ids(display_name: str) -> list[int]:
    """返回内层 Xwayland 上所有可见窗口（含子窗口）的 XID。

    这里只用 python-xlib 做遍历；创建透明光标仍走 ctypes。遍历失败的窗口会被
    跳过，因为“看不见光标”属于附加能力，不应该让截图失败。
    """
    try:
        from Xlib import X
        from Xlib import display as xdisplay
    except Exception as exc:  # noqa: BLE001
        log.debug("python-xlib 不可用，无法遍历窗口树：%s", exc)
        return []
    try:
        dpy = xdisplay.Display(display_name)
    except Exception as exc:  # noqa: BLE001
        log.debug("遍历 Xwayland 窗口树失败：%s", exc)
        return []
    ids: list[int] = []
    seen: set[int] = set()
    try:
        root = dpy.screen().root
        stack = [root]
        while stack:
            win = stack.pop()
            wid = getattr(win, "id", None)
            if wid is None or wid in seen:
                continue
            seen.add(wid)
            try:
                attrs = win.get_attributes()
                # root 本身也要处理：指针偶尔会落在窗口空隙上。
                if attrs.map_state == X.IsViewable:
                    ids.append(int(wid))
            except Exception:  # noqa: BLE001
                pass
            try:
                children = win.query_tree().children
            except Exception:  # noqa: BLE001
                continue
            stack.extend(children)
    finally:
        try:
            dpy.close()
        except Exception:  # noqa: BLE001
            pass
    return ids


class BlankX11Cursors:
    """上下文管理器：在若干 X11 窗口上临时定义全透明光标。"""

    def __init__(self, display_name: str, windows: list[int] | None = None) -> None:
        _load_xlib()
        assert _X11 is not None
        self.display_name = display_name
        self.dpy = _X11.XOpenDisplay(display_name.encode())
        if not self.dpy:
            raise RuntimeError(f"无法连接内层 Xwayland 显示 {display_name}")
        self.windows = list(windows) if windows is not None else visible_window_ids(display_name)
        self.cursor = 0
        self._saved: list[int] = []
        try:
            root = _X11.XDefaultRootWindow(self.dpy)
            bits = ctypes.create_string_buffer(b"\x00", 1)
            source = _X11.XCreateBitmapFromData(self.dpy, root, bits, 1, 1)
            mask = _X11.XCreateBitmapFromData(self.dpy, root, bits, 1, 1)
            fg = _XColor()
            bg = _XColor()
            self.cursor = _X11.XCreatePixmapCursor(
                self.dpy, source, mask, ctypes.byref(fg), ctypes.byref(bg), 0, 0
            )
            if source:
                _X11.XFreePixmap(self.dpy, source)
            if mask:
                _X11.XFreePixmap(self.dpy, mask)
            if not self.cursor:
                raise RuntimeError("创建透明 X11 光标失败")
            for wid in self.windows:
                _X11.XDefineCursor(self.dpy, wid, self.cursor)
                self._saved.append(wid)
            _X11.XSync(self.dpy, 0)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        """恢复所有窗口的默认 cursor 并释放连接（幂等）。"""
        if not self.dpy:
            return
        try:
            for wid in self._saved:
                _X11.XUndefineCursor(self.dpy, wid)
            _X11.XSync(self.dpy, 0)
            if self.cursor:
                _X11.XFreeCursor(self.dpy, self.cursor)
                self.cursor = 0
        finally:
            self._saved = []
            _X11.XCloseDisplay(self.dpy)
            self.dpy = None

    def __enter__(self) -> "BlankX11Cursors":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
        # 给 Weston 一点时间处理恢复后的光标图像，避免下一次截图仍是空白。
        time.sleep(0.08)
