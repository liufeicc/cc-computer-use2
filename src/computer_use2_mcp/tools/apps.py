"""工具：launch_app —— 在目标 display 启动应用（隔离沙箱的应用入口正路）。"""

from __future__ import annotations

import json
from typing import Any

from ..core.coordinator import Coordinator
from ..utils.errors import ComputerUseError, UserTakeoverError, to_friendly_text, to_tool_error


def register(mcp: Any, coord: Coordinator) -> None:
    """注册 launch_app 工具。"""

    @mcp.tool(
        name="launch_app",
        description=(
            "启动目标应用。command 用 shlex 解析（例如 'gedit' 或 "
            "'zenity --entry --title=T'），返回 {pid, command, display, argv}，其中 argv 是"
            "实际执行的命令行。Linux Weston 下应用被放进内层 Xwayland 沙箱，宿主桌面不受"
            "影响；每个 MCP 会话只允许启动一个主应用，第二次调用会被拒绝（应用自己的"
            "transient 对话框不受此限）。Windows 后端保持原有行为。"
            "启动后配合 wait_window 等窗口出现，再 get_ui_tree/click 操作。"
            "已知的单实例应用（gnome-terminal、gedit 等）会自动补上去单实例参数，"
            "返回的 argv 里可以看到补了什么。"
        ),
    )
    def launch_app(command: str, settle: float = 2.0) -> str:
        try:
            return json.dumps(coord.launch_app(command, settle=settle), ensure_ascii=False)
        except UserTakeoverError as exc:
            return str(exc)
        except ComputerUseError as exc:
            return f"❌ 启动失败：{exc}"
        except Exception as exc:  # noqa: BLE001
            # 非预期异常（依赖缺失/参数类型错/内部 bug…）也转成友好文本。
            # 少了这条会穿透到 MCP 层，模型只看到零信息量的
            # "Error executing tool X"（见 utils/errors.to_friendly_text）
            # M-47（折中）：这里由「返回文本」改为**抛 ToolError** —— SDK 会把文本原样
            # 放进 content 并置 is_error=True，客户端/日志这才分得清失败与成功调用
            # （原先一律 isError=false）。ComputerUseError 那条仍是普通文本返回，
            # 那是本项目既定的错误契约（CLAUDE.md：tools 只做参数解析 + 错误转友好文本）。
            raise to_tool_error(exc, "启动失败")
