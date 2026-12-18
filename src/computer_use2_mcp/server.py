"""
MCP server 入口（FastMCP + stdio）。

启动顺序（关键）：
  1. 最先 import _bootstrap 并调用 setup_gi_environment()，确保 GI_TYPELIB_PATH 指向系统 Atspi。
  2. 创建 FastMCP 实例。
  3. 创建 backend（平台工厂）+ coordinator（共享 RefTable）。
  4. 逐个 register 工具模块。
  5. main() 以 stdio 传输运行。

隔离沙箱**不在这里启动**（惰性）：server 是 Claude Code 会话启动即常驻拉起的 stdio
进程，若在此启 Weston 则每次开 Claude 都弹窗。改由首次工具调用触发，见
core/display.ensure_started 与 core/coordinator._needs_display。

backend 不可用时（非 Linux / AT-SPI 加载失败 / 无障碍开关未开），server 仍启动，
但工具调用返回友好错误，便于排查而非崩溃。
"""

from __future__ import annotations

import sys  # noqa: E402 —— `_configure_stdio` 在模块级用它（main 里那个 import 是局部的）

# ① 必须最先执行：配置 GI 环境（在任何 import gi 之前）
from . import _bootstrap

_bootstrap.setup_gi_environment()

# mcp 2.x 把 FastMCP 改名为 MCPServer；1.x 仍是 FastMCP。做兼容导入。
try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP  # noqa: E402
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP  # noqa: E402

from .backend.base import Backend, get_backend  # noqa: E402
from .core import session  # noqa: E402
from .core.coordinator import Coordinator  # noqa: E402
from .tools import (  # noqa: E402
    action, apps, find, layout, mouse, screen_text, screenshot, ui_tree, windows,
)
from .utils.errors import BackendUnavailableError  # noqa: E402
from .utils.logging import get_logger  # noqa: E402
from .utils.refs import RefTable  # noqa: E402

log = get_logger(__name__)


def _make_backend() -> Backend:
    """
    创建平台 backend；失败时返回一个「全部抛错」的占位 backend，保证 server 可启动。

    ⚠️ M-42：这里必须接**所有**异常，不能只接 `BackendUnavailableError`。
    `get_backend()` 内部还包含 `from .linux.backend import LinuxBackend` 这一串**模块导入**
    （见 backend/base.py 的工厂），导入链上任何别的异常（缺依赖、语法/属性错误、
    循环导入…）都不是 BackendUnavailableError —— 它会带 traceback **在 import 阶段**
    直接崩掉进程，`_UnavailableBackend` 根本来不及启用，与本节 docstring 的承诺相反
    （承诺是「失败时保证 server 可启动」）。多接一层，最坏也只是占位 backend 报出原因。
    """
    try:
        return get_backend()
    except BackendUnavailableError as exc:
        log.error("backend 初始化失败: %s", exc)
        return _UnavailableBackend(str(exc))
    except Exception as exc:  # noqa: BLE001
        log.exception("backend 初始化出现未预期异常（仍以占位 backend 启动）")
        return _UnavailableBackend(f"backend 初始化异常 {type(exc).__name__}: {exc}")


class _UnavailableBackend(Backend):
    """占位 backend：所有能力调用都抛 BackendUnavailableError，但允许 server 正常启动。"""

    name = "unavailable"

    def __init__(self, reason: str) -> None:
        self._reason = reason

    def _raise(self) -> None:
        raise BackendUnavailableError(self._reason)

    def is_available(self) -> bool:
        return False

    def list_apps(self) -> list[str]:
        self._raise()

    def get_tree(self, scope="active_window", app=None, max_depth=8, max_nodes=300):  # noqa: ANN001, ANN201
        self._raise()

    def find(self, text=None, role=None, app=None, interactive_only=True,  # noqa: ANN001, ANN201
             max_depth=12, limit=40):
        self._raise()
    # 注：两者的返回类型见 Backend ABC（QueryResult）。本类不实现任何能力，
    # 一律 _raise()，故无需构造返回值。

    def element_info(self, native):  # noqa: ANN001, ANN201
        self._raise()

    def is_alive(self, native):  # noqa: ANN001, ANN201
        self._raise()

    def focus(self, native):  # noqa: ANN001, ANN201
        self._raise()

    def invoke(self, native, action=None):  # noqa: ANN001, ANN201
        self._raise()

    def set_value(self, native, text):  # noqa: ANN001, ANN201
        self._raise()

    def element_screen_rect(self, native):  # noqa: ANN001, ANN201
        self._raise()

    def click_at(self, x, y, button=1, focus_window=True,  # noqa: ANN001, ANN201
                 repeat=1, delay_ms=100):
        self._raise()

    def drag_at(self, x1, y1, x2, y2, button=1,  # noqa: ANN001, ANN201
                steps=10, focus_window=True):
        self._raise()

    def type_text(self, text):  # noqa: ANN001, ANN201
        self._raise()

    def press_key(self, combo):  # noqa: ANN001, ANN201
        self._raise()

    def list_windows(self, limit=100):  # noqa: ANN001, ANN201
        self._raise()

    def wait_window(self, title_contains=None, window_id=None, timeout=10.0, poll=0.25):  # noqa: ANN001, ANN201, E501
        self._raise()

    def window_screen_pos(self, native):  # noqa: ANN001, ANN201
        self._raise()

    def screen_layout(self):  # noqa: ANN201
        self._raise()

    def screenshot(self, region=None, max_side=None, fmt="jpeg", quality=85):  # noqa: ANN001, ANN201, E501
        self._raise()

    def active_window_rect(self):  # noqa: ANN201
        self._raise()

    def read_text(self, region=None, min_conf=40.0):  # noqa: ANN001, ANN201
        self._raise()

    def active_window_title(self):  # noqa: ANN201
        self._raise()

    def describe_point(self, x, y, with_text=False):  # noqa: ANN001, ANN201
        self._raise()



def _capability_caveat() -> str:
    """
    本会话**稳定**的能力边界（拼进 MCP `instructions`，见 `SessionProvider.startup_caveat`）。

    为什么要有这一段：能力边界（"隔离模式下坐标级点击不可用"）若只写在工具返回里，
    模型要先**撞上一次拒绝**才知道 —— 那一轮是纯浪费，而且它极可能先去尝试坐标点击
    （标准工作流里"坐标兜底"是写着的一档）。放在 instructions 里，它在**决定怎么干活之前**
    就看到了，这与 act_sequence 那段引导是同一条理由（工具描述要等模型决定用它才读得到）。

    ⚠️ 取的是 `startup_caveat()` 而**不是** `capabilities().notes`：后者的文案随运行时
    状态变（沙箱在不在），而这里拼出来的字会被模型当整场的既定事实 —— 用一份会变的
    现状去填它，等于给它一句从头到尾都错、且它不会怀疑的话。判据写在那条 Protocol
    方法的 docstring 里，改这里之前先读它。

    ⚠️ 整段包在 try 里且失败只记日志：创建 server 是**进程启动的必经之路**，能力文案
    拿不到不该让 MCP 起不来。
    """
    try:
        text = session.MANAGER.startup_caveat()
    except Exception as exc:  # noqa: BLE001
        log.debug("startup_caveat 失败（忽略）: %s", exc)
        return ""
    if not text:
        return ""
    return f"**本会话的隔离与能力边界**：{text}"


def create_server() -> FastMCP:
    """构建并返回已注册全部工具的 FastMCP 实例。"""
    mcp = FastMCP(
        "cc-computer-use2",
        instructions=(
            "让 AGENT 操作目标应用。Linux 默认使用可见的 Weston kiosk 窗口承载内层 "
            "Xwayland 的单个 X11 主应用；Windows 保持原有隐藏桌面后端。"
            "核心理念：用无障碍元素树（结构化文本）感知界面，"
            "用元素级 do_action 操作（零坐标），替代『截图+坐标点击』。"
            "标准工作流：① get_ui_tree 看结构 → ② 找到目标元素的 [ref]（或用 find_element 搜）"
            "→ ③ click(ref)/type_text(ref)。"
            # ⚠️ 这段「效率约定」是**行为引导**，不是补充说明，删掉它会显著拖慢每一次任务：
            # 上面那三行标准工作流写的全是**单步**工具，模型照做就是「一步一次往返」。
            # 而实测（一次 DBeaver 任务 499s）工具自身只占 21s（4%），模型侧往返空档占
            # 478s（96%）——真正贵的是往返。故必须在此处把 act_sequence 明确成默认形态，
            # 只在工具描述里喊是不行的：工具描述要等模型**已经决定用它**才读得到。
            # 同时保留判据（「需要分支判断才拆开」），否则会退化成盲跑长序列，
            # 界面一旦没按预期变，后续步骤全打偏，回头收拾比省下的还贵。
            "**关键效率约定**：一次 MCP 往返本身要 30~70 秒，而工具执行只要零点几秒——"
            "**慢的是往返，不是操作**。所以凡是**下一步不依赖上一步结果**的连续动作，"
            "一律用 act_sequence 一次提交（它还能把 ui_tree / screenshot 作为最后一步，"
            "把「这一串做完之后界面长什么样」一并带回来，省掉专门确认的那次调用）；"
            "只有**需要看结果做分支判断**时才拆成多次调用。"
            "**灰区应用**（无元素树，如 SWT/Java、自绘控件、游戏、远程桌面）：优先用 "
            "get_screen_text（OCR 出带坐标的文本，读文字即可定位）；确实需要像素级判断时才用 "
            "screenshot——它费 token 且要你自己估算坐标。"
        ) + _capability_caveat(),
    )
    backend = _make_backend()
    coord = Coordinator(backend=backend, ref_table=RefTable())

    # 注册全部工具
    ui_tree.register(mcp, coord)
    find.register(mcp, coord)
    action.register(mcp, coord)
    mouse.register(mcp, coord)
    layout.register(mcp, coord)
    screenshot.register(mcp, coord)
    screen_text.register(mcp, coord)
    windows.register(mcp, coord)
    apps.register(mcp, coord)

    # ⚠️ 这里**绝不能**调 backend.is_available()（历史写法是 available=%s 打在这里）：
    # 它会一路走到 import_atspi() + get_desktop(0) + get_child_count()，即真连一条 AT-SPI
    # 总线。而本函数由模块级 `mcp = create_server()` 在**进程启动时**执行，此刻沙箱还没起
    # （惰性启动，要等首次工具调用），于是 reader 连上的是**宿主会话总线**。
    # 偏偏 libatspi 的 atspi_init() 是进程一次性的：连上哪条就永远是那条，之后 sync_bus()
    # 只能靠 Atspi.exit() 断开（而 exit 之后没有任何地方重新 init），
    # 结果是所有 a11y 工具恒报 "The application no longer exists"（2026-09-16 实测根因）。
    # 判定改到首次工具调用时按需进行——那条路径必经 coordinator._needs_display，
    # 届时沙箱已起、sync_bus() 已把 AT_SPI_BUS_ADDRESS 指向私有总线，首次 init 必然连对。
    log.info("cc-computer-use2 已就绪：backend=%s", backend.name)
    return mcp


# 模块级实例：供 `python -m computer_use2_mcp.server` 与 PyInstaller 入口使用
mcp = create_server()


def _selftest() -> int:
    """
    自检模式（--selftest）：不跑 stdio 循环，直接打印 backend/工具/屏幕布局状态。

    用途：验证冻结后的可执行文件能否加载 gi+Atspi、注册工具、读到桌面。
    返回进程退出码（0=正常）。
    """
    import asyncio
    import json

    info = session.MANAGER.ensure_ready()
    print(f"[selftest] session = {json.dumps(info, ensure_ascii=False)}")
    caps = session.MANAGER.capabilities()
    # 先拼成变量再打印：7 个字段铺开写比塞进一行 f-string 里清楚得多
    # （那行会变成三层引号嵌套、跨行、还要靠 `ensure_ascii=False` 收尾）。
    caps_json = json.dumps({
        "target": caps.target,
        "input_isolated": caps.input_isolated,
        "screen_isolated": caps.screen_isolated,
        "a11y_isolated": caps.a11y_isolated,
        "strong_mode": caps.strong_mode,
        "unimplemented": list(caps.unimplemented),
        "notes": list(caps.notes),
    }, ensure_ascii=False)
    print(f"[selftest] capabilities = {caps_json}")

    backend = _make_backend()
    # M-43：`is_available()` 会一路走到 AT-SPI 的 `get_desktop(0) + get_child_count()`。
    # 沙箱正常时它连的是**私有总线**（安全）；但「isolated 模式 + 沙箱没起来」时
    # `_desired_bus()` 返回 None，这次触碰就会落到**宿主总线**上 —— 而「Weston 缺失/
    # 启动失败」恰恰是文档明说用户会遇到的场景，也正是本自检最该给出有用结论的时候。
    # 故只在「isolated 且沙箱就绪」时才走 AT-SPI 判活；否则改用 X11 通道判活，
    # 与「selftest 不碰 AT-SPI」的约定保持一致。
    sandbox_ok = session.MANAGER.is_ready()
    if not sandbox_ok:
        print("[selftest] ⚠️ Weston 沙箱未就绪：跳过 AT-SPI 判活"
              "（避免触碰宿主总线），改用不碰 a11y 的判活通道")
        alive = backend.liveness()
        print(f"[selftest] 目标会话判活（不碰 a11y） = {alive}")
        if not alive:
            print("[selftest] ❌ Weston 不可用：检查 weston / weston-screenshooter / "
                  "xdotool / DISPLAY 设置")
            return 2
    else:
        # 只探一次：`is_available()` 在真 backend 里会碰 AT-SPI，而 selftest 的全部意义
        # 之一就是「尽量少碰它」（见上面的 M-43 说明）。原先这里连着调了两次。
        available = backend.is_available()
        print(f"[selftest] backend = {backend.name}, available = {available}")
        if not available:
            print(f"[selftest] ❌ AT-SPI 不可用：{getattr(backend, '_reason', None) or 'see log'}")
            return 2

    async def _list() -> list[str]:
        tools = await mcp.list_tools()
        return [t.name for t in tools]

    names = asyncio.run(_list())
    print(f"[selftest] 已注册工具({len(names)}) = {names}")

    coord = Coordinator(backend=backend, ref_table=RefTable())
    print("[selftest] screen_layout =", json.dumps(coord.screen_layout(), ensure_ascii=False))
    apps = backend.list_apps()
    print(f"[selftest] 桌面应用数 = {len(apps)}，前5 = {apps[:5]}")
    # 光圈状态：最常见的「怎么没看到红圈」就是它被 env 关了（CC_CU_CLICK_RING=0）或被
    # 按屏熔断（连续失败 2 次）。这里只读内存、不画圈（画圈要真点在屏上，那是 e2e 的事）。
    # 点击光圈是 Linux 专属能力（python-xlib + X11 SHAPE）。非 Linux 上要**显式申报缺失**
    # 而不是让这行 import 直接炸掉整个自检——「能力没有」是已知状态，不是故障。
    if session.IS_LINUX:
        from .backend.linux import ring as _ring

        print(f"[selftest] 点击光圈 = {json.dumps(_ring.status(), ensure_ascii=False)}")
    else:
        print(f"[selftest] 点击光圈 = 未实现（本平台不支持；unimplemented={list(caps.unimplemented)}）")
    print("[selftest] ✅ OK")
    return 0


def _configure_stdio() -> None:
    """
    把 stdout/stderr 显式设成 UTF-8 —— **Windows 上不做这件事会直接崩**。

    实测（2026-09-28，中文版 Windows 11）：`--selftest` 跑完全部检查、在**最后一行**
    `print("[selftest] ✅ OK")` 抛 `UnicodeEncodeError: 'gbk' codec can't encode
    character '\\u2705'`。根因不是"控制台不支持 emoji"，而是 **stdout 是管道时
    Python 用 locale 编码**（中文机 = cp936/GBK），而 ✅/❌/⚠️ 都不在 GBK 里；
    `chcp 65001` 也救不了（它改的是控制台，管不到 Python 对**管道**的编码选择）。
    后果很讽刺：检查全做完了，最后一行把自己打崩，退出码变成 1。

    ⚠️ 与 MCP 的 stdio 传输**不冲突**：SDK 自己就会把线缆重包成 UTF-8
    （`mcp/server/stdio.py`：`TextIOWrapper(..., encoding="utf-8")`），这里改的是
    `sys.stdout` 这个文本层，底层 buffer 不变。`errors="replace"` 是兜底：
    真遇到编码不了的环境，宁可显示成 `?`，也不要让整个进程死在一句日志上。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001 —— 冻结产物/被重定向的流可能不支持
            pass


def main() -> None:
    """
    入口：默认以 stdio 传输运行 MCP server；--selftest 则只自检后退出。

    （console_scripts / PyInstaller / `python -m computer_use2_mcp.server` 共用）
    """
    import sys

    # 再次确保环境就绪（冻结后 _bootstrap 已在 import 时执行，这里幂等保险）
    _bootstrap.setup_gi_environment()
    _configure_stdio()
    if "--selftest" in sys.argv[1:]:
        sys.exit(_selftest())
    # 隔离沙箱**不在此启动**（惰性）：本进程是 Claude Code 会话启动即常驻拉起的 stdio
    # server，在这里 start() 会导致每次开 Claude 都弹一个虚拟屏——哪怕整场会话一次都
    # 没用过本工具。改由首次工具调用触发（Coordinator 对外方法 → display.ensure_started）。
    mcp.run(transport="stdio")



if __name__ == "__main__":
    main()
