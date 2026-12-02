# UI 层

## 职责

构建主界面、插件页、通用设置页、悬浮窗基类、设置卡片、主题/托盘。

## 关键文件

| 文件 | 职责 |
|------|------|
| [`src/nightreign_overlay/ui/main_window.py`](../../src/nightreign_overlay/ui/main_window.py) | `FluentWindow` 主窗口、导航、插件页初始化 |
| [`src/nightreign_overlay/ui/pages/home.py`](../../src/nightreign_overlay/ui/pages/home.py) | 首页 |
| [`src/nightreign_overlay/ui/pages/plugin_page.py`](../../src/nightreign_overlay/ui/pages/plugin_page.py) | 插件页（设置/教程/重置） |
| [`src/nightreign_overlay/ui/pages/faq.py`](../../src/nightreign_overlay/ui/pages/faq.py) | 常见问题图文页 |
| [`src/nightreign_overlay/ui/pages/settings.py`](../../src/nightreign_overlay/ui/pages/settings.py) | 通用设置页 |
| [`src/nightreign_overlay/ui/components/diagnostic_export.py`](../../src/nightreign_overlay/ui/components/diagnostic_export.py) | 问题描述、图片附件和后台导出 ZIP，见 [诊断导出](../guides/diagnostic-export.md) |
| [`src/nightreign_overlay/ui/pages/about.py`](../../src/nightreign_overlay/ui/pages/about.py) | 关于页 |
| [`src/nightreign_overlay/ui/overlay.py`](../../src/nightreign_overlay/ui/overlay.py) | `OverlayWindow` 基类 + `OverlayManager` |
| [`src/nightreign_overlay/ui/components/setting_cards.py`](../../src/nightreign_overlay/ui/components/setting_cards.py) | 绑定 ConfigItem 的设置卡片 |
| [`src/nightreign_overlay/ui/components/overlay_settings.py`](../../src/nightreign_overlay/ui/components/overlay_settings.py) | 悬浮窗通用设置段 |
| [`src/nightreign_overlay/ui/components/page.py`](../../src/nightreign_overlay/ui/components/page.py) | `ScrollPage` / `SettingSection` |
| [`src/nightreign_overlay/ui/components/plugin_widgets.py`](../../src/nightreign_overlay/ui/components/plugin_widgets.py) | `PluginSwitch` 等 |
| [`src/nightreign_overlay/ui/components/reset_button.py`](../../src/nightreign_overlay/ui/components/reset_button.py) | 页面重置按钮 |
| [`src/nightreign_overlay/ui/theme.py`](../../src/nightreign_overlay/ui/theme.py) | 主题、图标映射 |
| [`src/nightreign_overlay/ui/tray.py`](../../src/nightreign_overlay/ui/tray.py) | 托盘图标与菜单 |

---

## 主窗口

### MainWindow

- `FluentWindow` 子类，使用普通窗口层级，不设置 `WindowStaysOnTopHint`。
- 主窗口层级不参与识别门控；窗口在前台时沿用既有 `ForegroundPolicy.detection_allowed` 规则。
- 左侧导航顺序：首页 → 功能插件页 → 基础插件页 → 调试插件页 → 常见问题 → 通用设置 → 关于。
- 导航项分组由 `PLUGIN_KIND_DISPLAY_ORDER` 决定。常见问题、通用设置内容及各插件的设置／教程内容在首次显示时创建；切换回页面时复用。插件加载与启停不等待页面创建。
- 关闭事件默认隐藏到托盘；`prepare_quit()` 后接受关闭。
- 主窗口显示且未最小化时，移动、缩放及窗口状态变化会保存几何信息（含最大化及还原尺寸）。启动时在原生窗口首次显示后恢复，托盘启动不会用隐藏窗口的初始尺寸覆盖记录。无可用记录时，按当前主屏工作区居中显示默认大小；Qt 会调整已断开屏幕上的旧位置。

### 关闭行为

```python
def closeEvent(self, event):
    if self._quitting:
        event.accept()
        return
    event.ignore()
    self.hide()
    self.hiddenToTray.emit()
```

### presenceChanged 信号

表示窗口是否在屏幕且未最小化，用于 `ForegroundPolicy.set_ui_active("main_window", present)`。

---

## 页面

### HomePage

- Banner（应用名/版本/渐变背景），与关于页共用；高度为 101 逻辑像素，文字垂直居中。
- 状态卡片：游戏前台、悬浮窗模式、已启用插件数。
- 插件快捷开关列表（仅 `settings_scope=PAGE`）。

### PluginPage

- 页头：图标、名称、描述、状态标签、启用开关。
- 选项卡：设置 / 教程。
- 设置选项卡有重置按钮；重置只在设置选项卡可见。
- 教程使用 `QTextBrowser` 加载本地化 Markdown，相对图片路径自动解析。教程和常见问题的正文按视口及屏幕 DPI 缓存本地图片的缩略图，不缓存原尺寸；收起正文段落时清理不再显示的缩略图，点击放大时才从文件读取原图。

### FaqPage

- 导航位于通用设置上方，使用问号图标。
- 使用与插件教程相同的 `TextBrowser` 加载本地化 Markdown，支持标题、列表、外链和相对路径图片。
- 内容放在 `src/nightreign_overlay/resources/faq/<语言>.md`，缺少对应语言时按中文、英文顺序回退。
- 图片可放在 FAQ 目录下，例如 `images/example.png`，在 Markdown 中写 `![说明](../images/example.png)`；资源随应用打包。

### SettingsPage

- 通用设置：语言、主题、主题色、悬浮窗模式、前台门控、启动最小化、日志级别。
- 嵌入 `settings_scope=GENERAL` 的插件设置（capture、crosshair、hud 等）。
- 关于页在“项目”和“致谢”之间放置“检查更新”组，提供从 v1.0.1 起的正式版更新日志、立即检查和启动时自动检查开关。`Application` 持有 `UpdateController`，后台线程同时访问 GitHub / Gitee / CNB，共享 10 秒检查期限，GUI 线程展示结果；下载同样在后台执行，通过 Qt 信号向更新弹窗持续报告已下载字节数和总大小；完整 ZIP 与分卷均显示累计进度，并每 500 毫秒更新最近 3 秒的下载速度（KiB/s 或 MiB/s），未知总大小时显示等待动画，完成或失败结果保留在弹窗中。关闭更新弹窗（含 Esc）会取消下载、中断当前读取并清理临时文件，保留已有目标文件；取消不会弹出失败提示或打开下载目录。下载开始、成功、失败与取消均记录日志，包含版本、来源及结束耗时。详情及镜像配置见 [Gitee 镜像配置](../development/releases/gitee-sync.md)。
- 打开数据目录/日志目录。
- 高级组中的“管理设置文件”卡片提供“导入”“导出”两个按钮，管理全部设置的 YAML 文件。导入先验证内容，再提示当前所有设置将丢失；确认并导入成功后立即重启。导出包含默认设置，文件使用 UTF-8 编码；音频等外部文件仅保存路径。
- 语言切换提示重启，并提供重启按钮。

### 截图方法检测

- 通用设置的“截图方式”卡片在方法下拉框旁提供“自动检测”按钮；点击后在确认弹窗中选择显示器，执行检测并保存最快的有效方法。首次提示与手动检测共用此弹窗及说明文本：“是否自动检测适合当前设备的截图方法？（大约需要5秒时间）”。界面仅提示完成或失败，各方法的验证结果、耗时与最终选择写入日志。
- 测试画面左上角同时显示简体中文、繁体中文、英文和日文等待提示，末行显示从 `5...` 开始、每秒递减的预计剩余秒数，最低为 `0...`，检测完成后关闭窗口。文字绘入 DirectX 交换链，不使用独立悬浮窗。
- Windows 首次显示主窗口时提示检测；若以托盘最小化启动，则延后到首次打开主窗口。提示与手动检测复用同一控制器，结果保存后不在启动或游戏重启时重测。
- 测试窗口、方法验证、保存与 mss 失败回退见[基础截图能力](../features/infrastructure.md#capture截图引擎)。

---

## 悬浮窗基类

### OverlayManager

- 持有所有已注册 `OverlayWindow`。
- 监听 `overlay_mode` 变化 → 对所有窗口 `apply_window_mode()`。
- 监听 `ForegroundPolicy.changed` → 对所有窗口 `update_visibility()`。
- 每 1 秒 `ensure_topmost()` 重申置顶。

### OverlayWindow

统一处理：

- 无边框透明模式 vs 普通窗口模式；十字准星这样的非交互标记可通过 `always_transparent` 始终使用透明模式
- 置顶、鼠标穿透、不抢焦点
- 拖动、位置持久化
- 透明度、缩放
- 前台门控

### 可见性规则

```python
def should_be_visible(self) -> bool:
    if not self._requested:
        return False
    if self.manager.transparent_mode:
        return self.manager.foreground.display_allowed
    return True
```

子类叠加自身条件：`return self_condition and super().should_be_visible()`。

### 输入模式

| 模式 | 行为 |
|------|------|
| `normal` | 可拖动 |
| `locked` | 不可拖动 |
| `passthrough` | 鼠标穿透（透明模式添加 `WindowTransparentForInput`） |

### 位置持久化

- 保存左上角坐标 + 保存时的宽度。
- 缩放/内容变化时按锚点（center/right）调整 x 坐标并持久保存。
- 尺寸变化时显式移动窗口，不依赖配置变更信号；启动时临时宽度恢复到保存宽度，可能得到与原配置相同的坐标，此时配置不会发出信号。
- 重置位置时通过 live window 计算默认坐标并立即写入配置。

### 必须保持的约束

- 不要直接调用 `show()` / `hide()`，应使用 `show_overlay()` / `hide_overlay()`。
- 不要用透明度 0 代替隐藏。
- 普通窗口模式豁免前台门控。
- 子类 `should_be_visible()` 必须以 `and super().should_be_visible()` 结尾。

---

## 设置卡片

### 卡片类型

| 卡片 | 绑定类型 | 用途 |
|------|---------|------|
| `ConfigSwitchCard` | `BoolOption` | 开关 |
| `ConfigChoiceCard` | `ChoiceOption` | 下拉选择 |
| `ConfigRangeCard` | `RangeOption[int]` | 整数滑块 |
| `ConfigDoubleSpinCard` | `RangeOption[float]` | 浮点计数器 |
| `ConfigColorCard` | `ColorOption` | 颜色选择 |
| `HotkeySettingCard` | 热键绑定 | 打开录制对话框 |
| `MultiButtonSettingCard` | 无配置 | 一个卡片多个操作按钮 |

音频设置卡片 AudioSettingCard 位于 ui/components/audio_settings.py，绑定独立 AudioCueConfig，提供音量滑块、本地文件选择／更换／清空、浮点秒数和立即测试播放。audio_section 构建功能页末尾的独立分组。

### HotkeySettingCard

- 左侧显示标题/描述。
- 中间可放 `accessories`（如 `RegionStatus`）和 `actions` 按钮。
- 右侧大按钮打开 `_HotkeySettingDialog`。

### _HotkeySettingDialog

- 模态录制窗口。
- 首个非空输入锁定设备类型。
- 只响应“增加按键”的状态；松开不会覆盖绑定。
- 提供清空、取消、确认。

### 必须保持的约束

- 卡片直接绑定 `ConfigItem`，双向同步。
- qfluentwidgets 自带卡片绑定全局 `qconfig`，会写到工作目录 `config/config.json`，因此不使用。

---

## 主题与托盘

### theme.py

- `app_icon()`：应用图标。
- `fluent_icon(name)`：将 `manifest.icon` 字符串映射为 `FluentIcon`。
- `apply_theme(config)`：应用主题/主题色。

### tray.py

- 菜单：显示/隐藏主界面、退出。
- 双击托盘图标打开主界面。
- 菜单显示期间设置 `ForegroundPolicy.set_ui_active("tray_menu", True)`。

---

## 推荐做法：新增一个悬浮窗

```python
class MyOverlay(OverlayWindow):
    position_anchor = "center"  # 或 "right"

    def __init__(self, manager, config, ...):
        super().__init__(manager, config, title, QSize(width, height))
        # 初始化内容

    def paint_overlay(self, painter: QPainter):
        # 在 base_size 坐标系内绘制
        ...

    def should_be_visible(self) -> bool:
        return self._my_condition and super().should_be_visible()
```

## 常见修改场景

| 场景 | 应修改位置 |
|------|-----------|
| 调整主窗口导航/关闭行为 | `ui/main_window.py` |
| 调整首页布局 | `ui/pages/home.py` |
| 调整插件页选项卡/重置 | `ui/pages/plugin_page.py` |
| 修改常见问题图文 | `resources/faq/`（内容）、`ui/pages/faq.py`（页面） |
| 调整通用设置 | `ui/pages/settings.py` |
| 调整悬浮窗通用行为 | `ui/overlay.py` |
| 新增设置卡片类型 | `ui/components/setting_cards.py` |
| 调整悬浮窗设置段 | `ui/components/overlay_settings.py` |
| 调整主题/图标 | `ui/theme.py` |
| 调整托盘菜单 | `ui/tray.py` |

[返回架构索引](README.md)
