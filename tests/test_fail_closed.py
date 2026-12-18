"""Linux 上 Weston 不可用时必须 fail-closed，不能回落到宿主 DISPLAY。"""

from __future__ import annotations

import sys

import pytest


def test_weston_start_failure_does_not_fall_back(monkeypatch):
    if not sys.platform.startswith("linux"):
        pytest.skip("仅 Linux Weston 显示层")

    from computer_use2_mcp.core.display.manager import DisplayManager
    from computer_use2_mcp.utils.errors import SandboxUnavailableError

    monkeypatch.setenv("DISPLAY", ":98765")
    mgr = DisplayManager()
    with pytest.raises(SandboxUnavailableError):
        mgr.start()
    assert not mgr.is_sandbox_up()
    # 启动失败的会话必须缓存同一错误；后续调用不得尝试回落到宿主 DISPLAY。
    with pytest.raises(SandboxUnavailableError) as again:
        mgr.start()
    assert "Weston" in str(again.value)
    with pytest.raises(SandboxUnavailableError):
        mgr.effective_display()


def test_weston_env_mode_is_ignored_for_linux(monkeypatch):
    if not sys.platform.startswith("linux"):
        pytest.skip("仅 Linux Weston 显示层")

    from computer_use2_mcp.core.display.manager import DisplayManager

    monkeypatch.setenv("CC_CU_DISPLAY_MODE", "real")
    mgr = DisplayManager()
    # Linux Weston 只有 isolated 模式；不因用户设置 real 而暴露宿主输入通道。
    assert mgr.mode == "isolated"
