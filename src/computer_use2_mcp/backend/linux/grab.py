"""Weston 输出抓取（backend.linux.grab）。

原来的 Linux 抓屏走 mss 抓 X11 root；在 Weston/Xwayland 下 rootless Xwayland
的 root 窗口没有合成内容，必须向 Weston 自己要合成后的输出。本模块把
`core.display.MANAGER.capture_png()` 得到的整幅 Weston 图像按 region 裁剪成
PIL RGB 图，并返回屏幕原点，接口与原工程保持一致。

调用者约定：
  - 截图工具显式传入 `include_mouse`；
  - OCR / 点击预览 / 点后对比默认抓“无鼠标”画面，避免指针遮挡文字或污染
    像素变化统计。
"""

from __future__ import annotations

import io
from typing import Any

from ...core import display
from ...utils.errors import BackendUnavailableError, ComputerUseError
from ..screen import changed_fraction, clamp_region as _clamp_region, draw_crosshair  # noqa: F401


def grab_rgb(
    region: tuple[int, int, int, int] | None = None,
    include_mouse: bool = False,
) -> tuple[Any, tuple[int, int]]:
    """抓整幅 Weston 输出或其中一块区域，返回 `(PIL.Image(RGB), 原点)`。

    原点 = 返回图像像素 (0,0) 对应的屏幕绝对坐标。Weston 输出的逻辑原点
    恒为 (0,0)，裁剪时随 region 处理。
    """
    try:
        from PIL import Image
    except Exception as exc:  # noqa: BLE001
        raise BackendUnavailableError(f"截图依赖缺失(pillow): {exc}") from exc

    try:
        data = display.MANAGER.capture_png(include_mouse=include_mouse)
    except ComputerUseError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ComputerUseError(f"Weston 抓屏失败：{exc}") from exc

    try:
        image = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception as exc:  # noqa: BLE001
        raise ComputerUseError(f"Weston 抓屏像素解码失败：{exc}") from exc

    if region is None:
        return image, (0, 0)

    try:
        x, y, w, h = (int(v) for v in region)
    except Exception as exc:  # noqa: BLE001
        raise ComputerUseError(f"截图区域非法：{region!r}") from exc
    if w <= 0 or h <= 0:
        raise ComputerUseError(f"截图区域尺寸非法：region={list(region)}（宽高必须为正）")
    width, height = image.size
    left = max(0, x)
    top = max(0, y)
    right = min(width, x + w)
    bottom = min(height, y + h)
    if left >= right or top >= bottom:
        raise ComputerUseError(
            f"截图区域超出 Weston 输出范围：region={list(region)}，"
            f"输出={width}x{height}"
        )
    cropped = image.crop((left, top, right, bottom))
    return cropped, (left, top)
