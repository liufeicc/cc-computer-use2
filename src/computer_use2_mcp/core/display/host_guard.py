#!/usr/bin/env python3
"""宿主 X11 上的“用户接管”输入保护器。

通过 XFixes 输入形状、被动按键抓取和键盘焦点保护，在关闭接管时阻止
真实鼠标/键盘事件进入 Weston；打开接管时恢复并拒绝 agent 接口的输入。

关闭接管时，输入形状保留窗口最右侧一条（图标栏宽度）放行，供嵌入窗口的
“用户接管”图标接收点击；Weston 内容其余区域仍完全屏蔽。
"""
from __future__ import annotations

import ctypes
import threading

from .constants import TAKEOVER_RAIL_WIDTH


class UserTakeoverError(RuntimeError):
    """用户接管窗口时，agent 输入接口返回的明确错误。"""


class _XRectangle(ctypes.Structure):
    """XRectangle 结构体（XFixesCreateRegion 需要 XRectangle 数组）。"""

    _fields_ = [
        ("x", ctypes.c_short),
        ("y", ctypes.c_short),
        ("width", ctypes.c_ushort),
        ("height", ctypes.c_ushort),
    ]


# Xlib/XFixes 初始化和封装。这里用 ctypes 直接调用已经安装的库，
# 避免为了一个演示再编译额外的 C 辅助程序。
_X11 = None
_XFIXES = None
_XEXT = None
_XLIB_READY = False
_XLIB_LOCK = threading.Lock()


def _load_xlib() -> None:
    global _X11, _XFIXES, _XEXT, _XLIB_READY
    if _XLIB_READY:
        return
    with _XLIB_LOCK:
        if _XLIB_READY:
            return
        x11 = ctypes.CDLL("libX11.so.6")
        xfixes = ctypes.CDLL("libXfixes.so.3")
        xext = ctypes.CDLL("libXext.so.6")
        c_void_p = ctypes.c_void_p
        c_ulong = ctypes.c_ulong
        c_int = ctypes.c_int
        c_char_p = ctypes.c_char_p

        x11.XInitThreads.argtypes = []
        x11.XInitThreads.restype = c_int
        x11.XOpenDisplay.argtypes = [c_char_p]
        x11.XOpenDisplay.restype = c_void_p
        x11.XCloseDisplay.argtypes = [c_void_p]
        x11.XDefaultRootWindow.argtypes = [c_void_p]
        x11.XDefaultRootWindow.restype = c_ulong
        x11.XGetInputFocus.argtypes = [c_void_p, ctypes.POINTER(c_ulong), ctypes.POINTER(c_int)]
        x11.XGetInputFocus.restype = c_int
        x11.XSetInputFocus.argtypes = [c_void_p, c_ulong, c_int, c_ulong]
        x11.XSetInputFocus.restype = c_int
        x11.XDisplayKeycodes.argtypes = [
            c_void_p, ctypes.POINTER(c_int), ctypes.POINTER(c_int)
        ]
        x11.XDisplayKeycodes.restype = c_int
        x11.XGrabKey.argtypes = [
            c_void_p, c_int, ctypes.c_uint, c_ulong, c_int, c_int, c_int
        ]
        x11.XUngrabKey.argtypes = [
            c_void_p, c_int, ctypes.c_uint, c_ulong
        ]
        x11.XFlush.argtypes = [c_void_p]
        x11.XSync.argtypes = [c_void_p, c_int]
        x11.XGetGeometry.argtypes = [
            c_void_p, c_ulong,
            ctypes.POINTER(c_ulong), ctypes.POINTER(c_int), ctypes.POINTER(c_int),
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
        ]
        x11.XGetGeometry.restype = c_int

        xfixes.XFixesQueryExtension.argtypes = [c_void_p, ctypes.POINTER(c_int), ctypes.POINTER(c_int)]
        xfixes.XFixesQueryExtension.restype = c_int
        xfixes.XFixesCreateRegion.argtypes = [c_void_p, c_void_p, c_int]
        xfixes.XFixesCreateRegion.restype = c_ulong
        xfixes.XFixesCreateRegionFromWindow.argtypes = [c_void_p, c_ulong, c_int]
        xfixes.XFixesCreateRegionFromWindow.restype = c_ulong
        xfixes.XFixesSetWindowShapeRegion.argtypes = [c_void_p, c_ulong, c_int, c_int, c_int, c_ulong]
        xfixes.XFixesDestroyRegion.argtypes = [c_void_p, c_ulong]

        x11.XFree.argtypes = [c_void_p]
        xext.XShapeGetRectangles.argtypes = [
            c_void_p,
            c_ulong,
            c_int,
            ctypes.POINTER(c_int),
            ctypes.POINTER(c_int),
        ]
        xext.XShapeGetRectangles.restype = c_void_p

        x11.XInitThreads()
        _X11 = x11
        _XFIXES = xfixes
        _XEXT = xext
        _XLIB_READY = True


class HostInputGuard:
    """按窗口控制的宿主 X11 输入屏蔽器和键盘焦点保护器。

    关闭接管时：
      - 通过 XFixes 把 Weston 宿主窗口的 ShapeInput 设为空，真实鼠标的
        Enter/Motion/Button 事件不会送到 Weston；
      - 对该窗口执行全部按键的被动键抓取，避免窗口管理器把焦点切回后
        物理按键进入 Weston；
      - 后台线程监视宿主 X11 输入焦点，如果焦点又被窗口管理器切回 Weston
        窗口，就立刻把焦点移到根窗口。
    打开接管时：
      - 释放按键抓取、恢复窗口的输入形状，并把键盘焦点设置给该窗口；
      - agent 的输入方法由 Instance 的 user_takeover 标志拒绝。
    """

    SHAPE_INPUT = 2
    SHAPE_BOUNDING = 0
    REVERT_TO_POINTER_ROOT = 1
    REVERT_TO_PARENT = 2
    ANY_MODIFIER = 0x8000
    GRAB_MODE_ASYNC = 1

    def __init__(self, display_name: str, window_id: str) -> None:
        _load_xlib()
        assert _X11 is not None and _XFIXES is not None
        self.display_name = display_name
        self.window = int(window_id, 0)
        self.takeover = False
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self.dpy = _X11.XOpenDisplay(display_name.encode())
        if not self.dpy:
            raise RuntimeError(f"无法连接宿主 X11 显示 {display_name}")
        event_base = ctypes.c_int()
        error_base = ctypes.c_int()
        if not _XFIXES.XFixesQueryExtension(
            self.dpy, ctypes.byref(event_base), ctypes.byref(error_base)
        ):
            _X11.XCloseDisplay(self.dpy)
            self.dpy = None
            raise RuntimeError("宿主 X11 不支持 XFixes，无法屏蔽输入")
        self.root = _X11.XDefaultRootWindow(self.dpy)
        self._keys_grabbed = False
        self._blocked_size: tuple[int, int] | None = None
        self._thread = threading.Thread(
            target=self._focus_watch_loop,
            name=f"x11-input-guard-{self.window}",
            daemon=True,
        )
        self._thread.start()
        # 默认关闭接管：屏蔽物理输入，由 agent 控制。
        self.set_takeover(False)

    def _current_focus(self) -> int:
        focus = ctypes.c_ulong()
        revert = ctypes.c_int()
        _X11.XGetInputFocus(self.dpy, ctypes.byref(focus), ctypes.byref(revert))
        return int(focus.value)

    def _window_size(self) -> tuple[int, int]:
        """读取宿主窗口当前宽高（用于算右侧图标栏的放行区域）。"""
        assert _X11 is not None
        root = ctypes.c_ulong()
        x = ctypes.c_int()
        y = ctypes.c_int()
        width = ctypes.c_uint()
        height = ctypes.c_uint()
        border = ctypes.c_uint()
        depth = ctypes.c_uint()
        _X11.XGetGeometry(
            self.dpy, self.window,
            ctypes.byref(root), ctypes.byref(x), ctypes.byref(y),
            ctypes.byref(width), ctypes.byref(height),
            ctypes.byref(border), ctypes.byref(depth),
        )
        return (int(width.value), int(height.value))

    def _set_empty_input_shape(self) -> None:
        """关闭接管时屏蔽窗口输入，但放行最右侧图标栏那一条。

        图标栏现在是 Weston 宿主窗口的子窗口，不再是独立浮动窗口：
        如果宿主窗口的输入形状整个为空，子窗口也可能收不到点击；所以输入
        形状保留最右侧一条 `TAKEOVER_RAIL_WIDTH` 的区域，让鼠标能点到图标栏，
        其余应用内容仍然全部屏蔽。
        """
        assert _XFIXES is not None
        width, height = self._window_size()
        rail_width = min(max(1, TAKEOVER_RAIL_WIDTH), max(1, width))
        rect = _XRectangle(
            max(0, width - rail_width),
            0,
            rail_width,
            max(1, height),
        )
        region = _XFIXES.XFixesCreateRegion(
            self.dpy, ctypes.cast(ctypes.byref(rect), ctypes.c_void_p), 1
        )
        if not region:
            raise RuntimeError("创建输入屏蔽区域失败")
        try:
            _XFIXES.XFixesSetWindowShapeRegion(
                self.dpy, self.window, self.SHAPE_INPUT, 0, 0, region
            )
            _X11.XSync(self.dpy, 0)
        finally:
            _XFIXES.XFixesDestroyRegion(self.dpy, region)
        self._blocked_size = (width, height)

    def _set_full_input_shape(self) -> None:
        assert _XFIXES is not None
        # 用窗口的 bounding shape 作为可输入区域，恢复后 Weston 能再次
        # 收到宿主鼠标的进入/移动/点击事件。
        region = _XFIXES.XFixesCreateRegionFromWindow(
            self.dpy, self.window, self.SHAPE_BOUNDING
        )
        if not region:
            raise RuntimeError("恢复窗口输入区域失败")
        try:
            _XFIXES.XFixesSetWindowShapeRegion(
                self.dpy, self.window, self.SHAPE_INPUT, 0, 0, region
            )
            _X11.XSync(self.dpy, 0)
        finally:
            _XFIXES.XFixesDestroyRegion(self.dpy, region)

    def _grab_all_keys(self) -> None:
        """在关闭接管期间抓取该窗口的全部按键，作为键盘屏蔽的兜底。

        即使窗口管理器把键盘焦点又切回 Weston 窗口，物理按键也会先被
        本保护器这个 X 客户端接收，而不会进入 Weston。打开接管时全部释放。
        """
        if self._keys_grabbed:
            return
        min_code = ctypes.c_int()
        max_code = ctypes.c_int()
        _X11.XDisplayKeycodes(
            self.dpy, ctypes.byref(min_code), ctypes.byref(max_code)
        )
        for keycode in range(min_code.value, max_code.value + 1):
            _X11.XGrabKey(
                self.dpy,
                keycode,
                self.ANY_MODIFIER,
                self.window,
                0,
                self.GRAB_MODE_ASYNC,
                self.GRAB_MODE_ASYNC,
            )
        _X11.XSync(self.dpy, 0)
        self._keys_grabbed = True

    def _ungrab_all_keys(self) -> None:
        if not self._keys_grabbed:
            return
        min_code = ctypes.c_int()
        max_code = ctypes.c_int()
        _X11.XDisplayKeycodes(
            self.dpy, ctypes.byref(min_code), ctypes.byref(max_code)
        )
        for keycode in range(min_code.value, max_code.value + 1):
            _X11.XUngrabKey(
                self.dpy, keycode, self.ANY_MODIFIER, self.window
            )
        _X11.XSync(self.dpy, 0)
        self._keys_grabbed = False

    def _focus_window(self) -> None:
        _X11.XSetInputFocus(
            self.dpy, self.window, self.REVERT_TO_PARENT, 0
        )
        _X11.XSync(self.dpy, 0)

    def _focus_root(self) -> None:
        _X11.XSetInputFocus(
            self.dpy, self.root, self.REVERT_TO_POINTER_ROOT, 0
        )
        _X11.XSync(self.dpy, 0)

    def set_takeover(self, enabled: bool) -> None:
        with self._lock:
            if enabled:
                self._ungrab_all_keys()
                self._set_full_input_shape()
                self._focus_window()
                self.takeover = True
            else:
                # 先屏蔽鼠标输入并抓取按键，再处理键盘焦点，避免切换瞬间
                # 或窗口管理器重新聚焦时漏事件。
                self._set_empty_input_shape()
                self._grab_all_keys()
                if self._current_focus() == self.window:
                    self._focus_root()
                self.takeover = False

    def _focus_watch_loop(self) -> None:
        """关闭接管时持续防止窗口管理器把键盘焦点切回 Weston 窗口。"""
        assert _X11 is not None
        dpy = _X11.XOpenDisplay(self.display_name.encode())
        if not dpy:
            return
        try:
            while not self._stop.wait(0.05):
                with self._lock:
                    if self.takeover:
                        continue
                    # 宿主窗口被用户缩放时，放行图标栏的那条输入形状要跟着移动，
                    # 否则旧尺寸的条带对不上窗口右边缘，图标栏就点不到了。
                    size = self._window_size()
                    if size != self._blocked_size:
                        self._set_empty_input_shape()
                    focus = ctypes.c_ulong()
                    revert = ctypes.c_int()
                    _X11.XGetInputFocus(dpy, ctypes.byref(focus), ctypes.byref(revert))
                    if int(focus.value) == self.window:
                        root = _X11.XDefaultRootWindow(dpy)
                        _X11.XSetInputFocus(dpy, root, self.REVERT_TO_POINTER_ROOT, 0)
                        _X11.XFlush(dpy)
        finally:
            _X11.XCloseDisplay(dpy)

    def input_shape_empty(self) -> bool:
        """查询宿主窗口的 ShapeInput 是否为空，用于检查鼠标屏蔽是否生效。"""
        assert _XEXT is not None
        count = ctypes.c_int()
        ordering = ctypes.c_int()
        rectangles = _XEXT.XShapeGetRectangles(
            self.dpy,
            self.window,
            self.SHAPE_INPUT,
            ctypes.byref(count),
            ctypes.byref(ordering),
        )
        if rectangles:
            _X11.XFree(rectangles)
        return count.value == 0

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.0)
        if self.dpy:
            self._ungrab_all_keys()
            _X11.XCloseDisplay(self.dpy)
            self.dpy = None


