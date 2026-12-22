"""DisplayManager 的会话 provider 侧面（core.display.provider）。

把 Weston 显示管理器包装成 `core.session.SessionProvider` 的形状。与原工程最大的
差别：
  - Linux 只有 Weston 窗口模式，不提供 real 回落；
  - 用户接管开关打开后，**会改变窗口状态的 Agent 操作**直接抛出
    `UserTakeoverError("用户已接管，请稍后再试")`；
  - 只读的截图/OCR 类边界操作仍允许（用户操作时 Agent 仍可以观察）；但
    `act_sequence` 作为可能含输入动作的批量入口，接管期间整体拒绝。
"""
from __future__ import annotations

from ...utils.errors import SandboxUnavailableError, UserTakeoverError
from ..session_types import OP_INJECT, SessionCapabilities
from .constants import _DEAD_AT_SPI_BUS, MODE_ISOLATED, log

TAKEOVER_MESSAGE = "用户已接管，请稍后再试"

# 这些 op 只是抓屏/OCR，读取画面不会触碰用户正在操作的窗口或输入设备。
# 其余通过 @_exclusive_screen 的 op（click/type/scroll/drag/press_key/act_sequence/
# launch_app...）在用户接管时一律拒绝。act_sequence 故意不在名单里：它可能封装
# 任意输入步骤，仅凭顶层 op 名无法判断是否有副作用，宁可整串拒绝。
_READONLY_OPS = frozenset({
    "screenshot_b64",
    "screenshot_image",
    "screenshot_to_file",
    "get_screen_text",
})


class SessionProviderMixin:
    """把 Weston DisplayManager 适配成 `session_types.SessionProvider`。"""

    # ---------- 身份 ----------
    def kind(self) -> str:
        return "weston"

    def target_label(self) -> str:
        return self.effective_display()

    # ---------- 准备 ----------
    def ensure_ready(self) -> dict:
        """惰性启动 Weston；失败直接抛错，调用方不得退回宿主桌面。"""
        return self.ensure_started()

    def is_ready(self) -> bool:
        return self.is_sandbox_up()

    # ---------- 闸门 ----------
    def require(self, op: str, *, kind: str = OP_INJECT) -> None:
        """执行任何会改变 Weston 会话的操作前的统一闸门。

        顺序：
          1. 确保 Weston 已启动；
          2. 未就绪就抛 `SandboxUnavailableError`，不静默回落到宿主 DISPLAY；
          3. 用户接管时，除只读抓屏/OCR 外全部拒绝。
        """
        if not self.is_sandbox_up():
            self.ensure_started()
        if not self.is_sandbox_up():
            raise SandboxUnavailableError(
                f"[{op}] Weston 窗口不可用，已拒绝执行；本会话不会回落到宿主桌面。"
            )
        if self.takeover_active() and op not in _READONLY_OPS:
            raise UserTakeoverError(TAKEOVER_MESSAGE)
        # kind 在 Linux Weston 下只做接口兼容；输入/截图都发生在内层 Xwayland，
        # 不会落到用户真实桌面，因此不需要 Windows 那种全局输入白名单。
        _ = kind

    def guard(self) -> str | None:
        """不做“指针进入窗口就自动礼让”的旧逻辑。

        新工程用显式用户接管开关：开关关着时物理输入已被宿主输入守卫屏蔽，
        开关打开时 require() 直接拒绝 Agent 操作。返回 None 表示无需额外等待。
        """
        return None

    def global_input_note(self) -> str | None:
        """Linux 的输入只进入内层 Xwayland，不触碰用户真实桌面。"""
        return None

    def startup_caveat(self) -> str:
        """首次工具调用时模型需要知道的稳定边界。"""
        return (
            "本会话使用 Weston kiosk 窗口：首次工具调用会打开一个可见的 Weston 窗口，"
            "每个 MCP 会话只允许一个主应用；应用自己弹出的 transient 对话框保持原尺寸，"
            "没有 transient 关系的独立二级窗口仍会被 kiosk 全屏。"
            "窗口右侧图标栏里的“用户接管”图标打开后，用户真实键鼠可操作窗口，Agent 的点击、"
            "输入、拖拽、滚轮、启动应用和 act_sequence 会返回“用户已接管，请稍后再试”，"
            "读取类工具仍可用；关闭接管后 Agent 才能重新操作。"
            "截图通过 Weston 合成器获取，只包含 Weston 内部画面，不包含宿主桌面。"
        )

    # ---------- 能力申报 ----------
    def capabilities(self) -> SessionCapabilities:
        """如实申报当前 Weston 会话状态；每次现算，不缓存。"""
        if not self.is_sandbox_up():
            return SessionCapabilities(
                target="isolated",
                input_isolated=False,
                screen_isolated=False,
                a11y_isolated=False,
                strong_mode=False,
                notes=("Weston 窗口尚未就绪：操作会被拒绝，不会回落到宿主桌面。",),
            )
        bus = self.sandbox_at_spi_bus()
        notes = []
        if self.takeover_active():
            notes.append("用户接管开关已打开：Agent 的输入类操作当前会被拒绝。")
        if bus == _DEAD_AT_SPI_BUS:
            notes.append(
                "私有 AT-SPI 总线未绑定：本会话没有无障碍树，只剩 OCR/坐标通道；"
                "宿主 a11y 总线不受影响。"
            )
        return SessionCapabilities(
            target="isolated",
            input_isolated=True,
            screen_isolated=True,
            a11y_isolated=bus != _DEAD_AT_SPI_BUS,
            strong_mode=True,
            notes=tuple(notes),
        )
