"""与 Weston 窗口无关的接口契约测试。"""

from __future__ import annotations

import asyncio

EXPECTED_TOOLS = {
    "get_ui_tree", "find_element", "element_info", "click", "type_text",
    "press_key", "get_last_click_image", "act_sequence", "double_click",
    "scroll", "drag", "get_screen_layout", "screenshot", "get_screen_text",
    "list_windows", "wait_window", "launch_app",
}


def test_server_registers_all_17_tools():
    from computer_use2_mcp.server import mcp

    tools = asyncio.run(mcp.list_tools())
    assert mcp.name == "cc-computer-use2"
    assert {t.name for t in tools} == EXPECTED_TOOLS
    assert len(tools) == 17


def test_screenshot_schema_exposes_include_mouse():
    from computer_use2_mcp.server import mcp

    tools = asyncio.run(mcp.list_tools())
    shot = next(t for t in tools if t.name == "screenshot")
    props = shot.input_schema["properties"]
    assert "include_mouse" in props
    assert props["include_mouse"]["default"] is True
    assert props["include_mouse"]["type"] == "boolean"


def test_launch_app_description_states_single_primary_app_limit():
    from computer_use2_mcp.server import mcp

    tools = asyncio.run(mcp.list_tools())
    app = next(t for t in tools if t.name == "launch_app")
    assert "一个主应用" in (app.description or "")


def test_takeover_error_message_is_exact():
    from computer_use2_mcp.utils.errors import UserTakeoverError

    assert str(UserTakeoverError("用户已接管，请稍后再试")) == "用户已接管，请稍后再试"


def test_takeover_rail_geometry_docks_to_right_edge():
    from computer_use2_mcp.core.display.takeover_button import RAIL_WIDTH, rail_geometry

    assert rail_geometry(120, 70, 1600, 1000) == (
        120 + 1600 - RAIL_WIDTH, 70, RAIL_WIDTH, 1000,
    )


def test_takeover_rail_geometry_clamps_to_narrow_host():
    from computer_use2_mcp.core.display.takeover_button import rail_geometry

    assert rail_geometry(10, 20, 30, 40) == (10, 20, 30, 40)


def test_takeover_palette_follows_window_color():
    from computer_use2_mcp.core.display.takeover_button import _palette_for_rgb, _rgb

    light = _palette_for_rgb((232, 232, 230))
    assert _rgb(light["rail_bg"]) == (232, 232, 230)
    assert sum(_rgb(light["icon_off"])) < 300  # 浅色窗口上用深色图标

    dark = _palette_for_rgb((30, 30, 30))
    assert _rgb(dark["rail_bg"]) != (0, 0, 0)
    assert sum(_rgb(dark["icon_off"])) > 300  # 深色窗口上用浅色图标


def test_takeover_palette_never_uses_pure_black():
    from computer_use2_mcp.core.display.takeover_button import _palette_for_rgb, _rgb

    palette = _palette_for_rgb((0, 0, 0))
    assert _rgb(palette["rail_bg"]) != (0, 0, 0)


def test_takeover_palette_waits_for_stable_color():
    from computer_use2_mcp.core.display.takeover_button import (
        DEFAULT_PALETTE, TakeoverRailUI, _rgb,
    )

    ui = TakeoverRailUI.__new__(TakeoverRailUI)
    ui._sampled_rgb = None
    ui._candidate_rgb = None
    ui._candidate_since = 0.0
    ui._palette = dict(DEFAULT_PALETTE)
    ui._tooltip = None
    ui._tooltip_label = None
    ui._render = lambda: None
    # 模拟应用启动：先出现瞬间深色（空白 Weston / splash），然后才是浅色窗口。
    samples = iter([
        (0, 0, 0), (0, 0, 0), (0, 0, 0), (232, 232, 230),
        (232, 232, 230), (232, 232, 230), (232, 232, 230),
    ])
    ui._sample_window_color = lambda: next(samples)
    ui._refresh_palette(now=0.0)
    ui._refresh_palette(now=2.0)
    ui._refresh_palette(now=3.0)
    assert _rgb(ui._palette["rail_bg"]) == _rgb(DEFAULT_PALETTE["rail_bg"])
    ui._refresh_palette(now=5.0)
    ui._refresh_palette(now=10.0)
    ui._refresh_palette(now=12.0)
    assert _rgb(ui._palette["rail_bg"]) == _rgb(DEFAULT_PALETTE["rail_bg"])
    ui._refresh_palette(now=13.1)
    assert _rgb(ui._palette["rail_bg"]) == (232, 232, 230)
