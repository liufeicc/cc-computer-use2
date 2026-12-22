# cc-computer-use2

以 **Weston + Xwayland** 为 Linux 显示后端的 computer-use MCP Server。

本工程只包含 MCP Server；**不包含 DSH 插件**。Linux 上每个 MCP 会话对应一个可见的
Weston kiosk 窗口与一个主应用；Windows 后端从 `cc-computer-use` 原样迁移（保持原有
隐藏桌面行为），macOS 不实现。

## 能力

- **AT-SPI 无障碍树**：每个会话启动私有 AT-SPI 总线，不与宿主无障碍总线混用。
- **Weston 合成器截图**：通过 `weston-screenshooter` 只截 Weston 内部画面；
  `screenshot(include_mouse=...)` 可控制是否包含 Weston 光标。
- **单主应用**：`launch_app` 每次会话只允许成功启动一个主应用；第二次会明确拒绝。
  应用自己弹出的 transient 对话框（带 `WM_TRANSIENT_FOR` / xdg parent）在 kiosk
  中保持客户端自己的尺寸；没有 transient 关系的独立二级窗口仍会被 kiosk 全屏。
- **用户接管开关**：每个 Weston 窗口右侧有一条 **嵌在窗口内部的右侧图标栏**（由独立
  Tk 进程绘制，通过 `XReparentWindow` 嵌成 Weston 宿主窗口的子窗口，不是置顶浮动
  窗口；宿主窗口输入形状在关闭接管时只放行这条图标栏）；图标栏底色会采样宿主窗口
  颜色跟随主题（主应用启动后才开始采样，新颜色需连续稳定约 8 秒才切换，避免启动
  瞬间空白 Weston / splash 画面导致颜色闪烁；采样失败退回浅色，不用纯黑），栏顶的
  “用户接管”图标在关闭时用与窗口明暗对比的配色、打开时变红，悬停显示文字提示。
  关闭时真实键鼠被宿主输入保护屏蔽，Agent 控制窗口；打开后真实键鼠可以操作窗口，
  Agent 的点击/输入类操作返回“用户已接管，请稍后再试”，读取类工具仍可用。
- **失败关闭**：Linux 只支持 Weston 窗口模式；Weston/Xwayland 启动失败直接报错，
  不提供 `real` 或宿主 DISPLAY 回落。
- **17 个 MCP 工具**：

  | 工具 | 简要作用 |
  |---|---|
  | `get_ui_tree` | 读取 AT-SPI 无障碍元素树，给可交互元素分配 `ref` |
  | `find_element` | 按文本/角色/应用搜索元素 |
  | `element_info` | 单元素详情、状态、矩形与 actions |
  | `get_screen_text` | OCR 读取屏幕文字及坐标 |
  | `click` | 元素级优先、坐标级兜底的点击，带落点证据 |
  | `double_click` | 坐标级双击 |
  | `scroll` | 滚轮滚动 |
  | `drag` | 连续插值拖拽 |
  | `type_text` | 元素 `set_value` 优先，键盘/剪贴板输入兜底 |
  | `press_key` | 快捷键注入 |
  | `get_last_click_image` | 回看最近一次坐标点击的预览与偏差 |
  | `act_sequence` | 批量执行动作与感知步骤 |
  | `launch_app` | 启动目标应用；Linux 每个会话限一个主应用 |
  | `list_windows` | 可见窗口清单 |
  | `wait_window` | 等待指定窗口出现 |
  | `get_screen_layout` | 输出尺寸与布局 |
  | `screenshot` | 截图，支持 `include_mouse` |

## Windows 后端

Windows 后端从 `cc-computer-use` 原样迁移：UIA 感知、隐藏桌面、按窗口渲染等行为
保持原样；`screenshot(include_mouse=...)` 参数接受但忽略。Windows 的隐藏桌面依赖
原工程已声明的 `uiautomation` 与 WinRT OCR 依赖，由 `pyproject.toml` 的平台标记自动
安装。本工程只验证了 Linux Weston 路径，未重新在 Windows 真机上复验。macOS 不做实现。


## 系统依赖（Linux）

- Python 3.12+
- `weston`（13.x 验证）、`weston-screenshooter`
- `xdotool`、`xdpyinfo`、`xwininfo`、`wmctrl`、`xclip`
- `tesseract-ocr` + 简体中文语言包（OCR 灰区感知）
- `tkinter`（用户接管右侧图标栏）
- AT-SPI：`gir1.2-atspi-2.0` / `libatspi`、`dbus-daemon`、`at-spi2-registryd`
- 宿主必须有可连接的 X11 `DISPLAY`（GNOME Shell/X11 下验证）。仅 Wayland 会话的
  宿主不在本工程支持范围内。

开启无障碍开关（读取 GTK 应用树所需）：

```bash
gsettings set org.gnome.desktop.interface toolkit-accessibility true
```

## 安装

```bash
# 系统依赖示例（Debian/Ubuntu）
sudo apt install -y weston xdotool x11-utils wmctrl xclip \
  tesseract-ocr tesseract-ocr-chi-sim python3-tk \
  gir1.2-atspi-2.0 dbus at-spi2-core

# Python 依赖；pygobject 建议使用系统包或 conda-forge，不要用 pip 硬装
uv venv --system-site-packages .venv
uv pip install --python .venv/bin/python -e '.[dev]'
```

也可以使用已有的 conda 环境（Python ≥3.12）运行：

```bash
PYTHONNOUSERSITE=1 pip install -e .
```

## 运行

```bash
# 自检：启动 Weston 并检查工具、无障碍、屏幕布局
PYTHONPATH=src .venv/bin/python -m computer_use2_mcp.server --selftest

# MCP stdio server
PYTHONPATH=src .venv/bin/python -m computer_use2_mcp.server

# 安装后也可用 console script
computer-use2-mcp
```

MCP Server 是惰性的：启动进程本身不弹窗，**第一次工具调用**时才启动 Weston。
每个 MCP 进程会打开一个独立的 Weston 窗口；多个会话并存时，需要由 MCP 客户端
按会话分别启动进程（本工程不提供 DSH 挂载插件）。

## 环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `CC_CU_WESTON_SCREEN` | `1600x1000` | Weston 输出尺寸；优先级高于旧变量 |
| `CC_CU_SANDBOX_SCREEN` | `1600x1000` | 兼容 `cc-computer-use` 的窗口尺寸变量 |
| `CC_CU_OCR_LANG` | `chi_sim+eng` | tesseract OCR 语言 |
| `CC_CU_CLICK_RING` | `1` | 是否显示点击光圈 |
| `CC_CU_CLICK_PREVIEW` | `1` | 是否生成坐标点击准星预览图 |

Linux 下 `CC_CU_DISPLAY_MODE` 只接受 Weston 窗口模式；即使设置为 `real`，也不会
回落到宿主桌面。`CC_CU_ALLOW_GLOBAL_INPUT` 只属于 Windows 后端。

## 截图接口

`screenshot` 工具新增参数：

- `include_mouse=true`（默认）：截取包含 Weston 光标。
- `include_mouse=false`：截图时临时把内层 Xwayland 可见窗口的 cursor 置为透明，
  截完恢复。

截图始终来自 Weston 合成器输出，**只包含 Weston 窗口内部画面**，不包含宿主桌面
或宿主窗口。

## 已知限制

- 只支持 X11 应用（通过内层 Xwayland）；原生 Wayland 应用不走本工程的
  xdotool/AT-SPI 通道。
- 非 transient 独立二级窗口会被 kiosk 全屏；这是保留 kiosk 单窗口策略的代价。
- 无光标截图恢复时使用 `XUndefineCursor`，无法保存应用自定义 cursor；若应用对
  文本控件设置了特殊 pointer，截图后该窗口的 pointer 可能退回默认形态。
- 用户接管图标栏依赖 `tkinter`；没有 Tk 时 Weston 会话会启动失败并给出原因。
- Linux 不提供 real 模式；Weston 不可用时工具直接拒绝。
- Windows 后端按原样迁移；其 `screenshot(include_mouse=...)` 参数接受但忽略（按
  窗口渲染本身不包含交互桌面光标）。
- macOS 不实现。

## 开发验证

```bash
# 静态接口契约 + Weston 失败关闭测试（不需要打开窗口）
PYTHONPATH=src .venv/bin/python -m pytest tests -q

# 启动 Weston，检查 AT-SPI、工具注册、屏幕布局
PYTHONPATH=src .venv/bin/python -m computer_use2_mcp.server --selftest
```

完整的 Weston 窗口/按钮/输入隔离验证需要图形运行时；请在带 `weston`、`Xephyr`
的 Linux 环境里用 `--selftest` 或真实 MCP 客户端验收。测试不应直接操作你正在使用
的真实桌面：开发和验收优先使用离屏 Weston + Xephyr 虚拟主机。
