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
