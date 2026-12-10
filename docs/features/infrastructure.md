# 基础插件层

> 基础插件 `kind=infrastructure`，默认启用，用户不能开关，为功能插件提供截图、热键、共享 HUD、区域标定能力。

---

## audio_capture（音频采集）

「启用音频采集」默认开启。关闭后停止回环采集和自动重试，清空监听波形，并忽略尚未显示的采集诊断。重新开启后，有订阅需求时自动恢复。

通用设置的「音频采集」组提供两种 Windows WASAPI 回环方式和实时波形。「采集特定进程」默认按进程名寻找 `nightreign.exe`，也可从窗口列表选择进程。辅助程序会尝试激活该进程树的 WASAPI 回环。激活失败时，应用会提示音频采集失败，并在日志中记录 WASAPI 错误。「采集特定设备」可选择系统默认设备或指定输出设备，采集该设备的混音。

缩圈计时启用音频检测，或通用设置中的波形可见时，基础插件才会启动采集。关闭最后一个使用方会释放流。`AudioCaptureApi` 共享只读 48 kHz 立体声 PCM，流重连或遇到数据间断时会更新流标识。开发环境可在仓库根目录用 PowerShell 运行 `scripts/build_audio_capture.ps1` 构建辅助程序，正式构建会自动打包。

## capture（截图引擎）

「启用截图」默认开启。关闭后暂停共享截图和截图方法检测，单次取帧请求返回无帧。重新开启后，已有订阅会自动恢复。区域标定仍可使用独立的屏幕预览。

### 文件

- [`src/nightreign_overlay/plugins/capture/plugin.py`](../../src/nightreign_overlay/plugins/capture/plugin.py)
- [`src/nightreign_overlay/plugins/capture/api.py`](../../src/nightreign_overlay/plugins/capture/api.py)
- [`src/nightreign_overlay/plugins/capture/config.py`](../../src/nightreign_overlay/plugins/capture/config.py)
- [`src/nightreign_overlay/plugins/capture/win32.py`](../../src/nightreign_overlay/plugins/capture/win32.py)
- [`src/nightreign_overlay/plugins/capture/detection.py`](../../src/nightreign_overlay/plugins/capture/detection.py)
- [`native/CaptureProbe/main.cpp`](../../native/CaptureProbe/main.cpp)

### 职责

提供共享帧捕获，避免各检测插件各自截图。

### Capture modes

| 模式 | 后端 | 说明 |
|------|------|------|
| `gdi`, `framepool`, `dxgi_desktop_dup`, `dxgi_desktop_dup_window`, `printwindow`, `screendc` | MaaWin32Screencap pinned method | Fixed single method; no automatic speed test |
| `mss`（默认） | mss 虚拟桌面整帧 | 未检测及检测失败时使用；也用于 macOS 开发 |


截图方式仅提供固定方法，旧配置的 `auto`、`foreground`、`background` 迁移为 `mss`。Windows 首次显示主窗口时提示执行一次截图方法检测，确认后在主显示器原生分辨率下打开 D3D12 Flip Discard 无边框全屏窗口，无需启动游戏。画面为低对比度深色山景，仅月亮两半缓慢对调明暗。检测六种 Maa 方法时，通过月亮两半与附近天空的相对亮度判断是否抓到最新画面，每种方法在明暗对调前后各验证三帧；按六次有效截图耗时的中位数选出最快方法并保存，连接、等待和像素校验不计入测速。下次启动直接使用固定结果，不再自动测速。

Windows 的“通用设置 → 截图设置”提供“允许截图将游戏窗口拉到前台”，默认开启，修改后无需重启。它控制 DXGI 窗口复制和 ScreenDC 对游戏或指定截图进程窗口的前台激活尝试。关闭后仍用原方法取图，不会主动抢焦点或把目标窗口提到上层；窗口被遮挡时可能截到遮挡物，导致识别失败。其他截图方式不主动将目标窗口拉到前台。此选项与“仅在游戏时显示和检测”独立；自动检测使用独立的测试窗口，不会拉起游戏窗口。

固定 Maa 方法在游戏或指定进程窗口尚未出现、已关闭时进入等待状态，每次等待仅记录一次 warning，不输出异常堆栈；首次等待 1 秒重试，之后维持 2 秒的重试退避上限。成功出图后重置退避并记录恢复；切换方法、目标进程或停用插件会清除等待状态。此时保留所选方法，检测流程失败时的 mss 回退不影响运行中的等待逻辑。

通用设置的“截图方式”卡片在方法下拉框旁提供“自动检测”按钮，点击后可在确认弹窗中选择显示器并重新执行。首次提示与手动检测共用同一确认弹窗和说明文本。界面仅提示完成或失败，日志记录每种方法的验证结果、耗时样本和最终选择，不展示详细结果表。检测期间暂停生产取图并丢弃旧帧，测试程序在独立进程中运行；每种原生连接在下一种开始前关闭，避免同进程 DXGI 重复捕获冲突。组件缺失、启动失败、超时（90 秒）、异常退出、无有效方法或报告损坏均保存 `mss` 并说明原因；确认弹窗取消时保留原设置，测试窗口 Esc 关闭按失败处理。手动修改截图方式会取消仍在进行的检测。

首次提示取消后不再自动提示，可随时从通用设置执行。macOS 不运行 DirectX 检测。指定截图进程只对 Maa 固定方法生效；模拟窗口结果不能保证其他游戏呈现方式、独占全屏、HDR 或远程串流窗口的兼容性。更换显示器、显卡或显示设置后可手动重测。操作及源码构建见[多屏截图与 DPI](../guides/multiscreen-capture.md)。
### API

```python
class CaptureApi:
    def latest_frame(self) -> FrameCaptured | None: ...
    def request_frame(self, callback: Callable[[FrameCaptured | None], None]) -> None: ...
    def acquire_stream(self, owner: str) -> None: ...
    def release_stream(self, owner: str) -> None: ...
    def hdr_enabled(self) -> bool: ...
    def game_client_rect(self) -> QRect | None: ...
    def capture_status(self) -> str: ...  # inactive, waiting, running
    def capture_method(self) -> str | None: ...  # 实际方法名，如 GDI、FRAMEPOOL 或 mss
```

`capture_status()` 描述共享截图流是否启用及 Maa 是否成功取帧；`capture_method()` 返回正常运行时的实际方法名。`CaptureSetupApi` 在插件加载时提供首次提示入口，由应用启动层调用；通用设置中的检测卡片由截图插件创建。

### 数据流

```
功能插件 acquire_stream(owner)
        │
        ▼
CapturePlugin._timer 启动
        │
        ▼
_capture_stream_tick() → 发出 queued 请求（忙时丢弃该 tick）
        │
        ▼
_CaptureWorker._grab()（独立 QThread，mss / Maa）
        │
        ▼
make_frame(image, hdr=...) → queued 回传 GUI 线程 → 发布 FrameCaptured
        │
        ▼
各订阅者 _on_frame(frame)
```

### 辅助函数

- `crop_rgb(frame, region)`：裁剪为 `(h, w, 3)` uint8 RGB numpy 数组。
- `resize_to_height(image, height)`：保持宽高比缩放到指定高度。
- `hdr_to_sdr(image)`：gamma 色调映射。
- `normalize_image(image)`：LAB + CLAHE，用于地图检测 HDR。

### 必须保持的约束

- 首个 `acquire_stream` 启动定时截图；最后一个 `release_stream` 停止。
- `request_frame()` 提交与结果回传都检查 `ForegroundPolicy.detection_allowed`，回调始终在 GUI 线程执行。
- mss/Maa 后端的创建、截图和关闭全部位于专用截图线程；GUI 线程只管理定时器和结果。
- 帧流最多保留一个在途请求；切换模式以 generation 丢弃旧结果、释放旧后端并清空缓存。
- 截图后端返回独立拥有像素的 `QImage`，工作线程直接移交该图像，不重复复制整帧。Windows Maa 后端在调用内直接从仍有效的 DLL 缓冲复制到 Qt 拥有的图像，不经过中间 `bytes`；借用指针不跨抓取或线程边界。`FrameCaptured.image` 对所有订阅者及 `latest_frame()` 是共享只读数据；需要修改时用 `crop_rgb()` 或另行拷贝。
- Windows `mss` 整帧使用 `QImage.offset()` 记录物理桌面原点，兼容负坐标副屏。
- macOS 关闭 nominal-resolution 选项，逐屏抓取原生像素并合成共享帧；需要显式选择“兼容 (mss)”模式。
- macOS 的屏幕原点按桌面最大 DPR 放置，屏内坐标按本屏 DPR 缩放；`core/screens.py` 统一标定、预览和地图/血条悬浮窗的转换。
- Windows DLL 图像使用当前客户区的物理桌面原点，抓取前后检查窗口位置/尺寸，变化时丢弃该帧并重试；DLL 尺寸与物理客户区不一致时按客户区尺寸归一化。
- Windows 客户区几何查询临时启用线程 per-monitor DPI awareness，并在结束时恢复原上下文。
- 多屏验证范围、实机诊断脚本及 macOS 副屏重新标定要求见 [多屏截图与 DPI](../guides/multiscreen-capture.md)。

### 推荐做法：消费截图

```python
def on_activate(self):
    capture = ctx.services.require(CaptureApi)
    ctx.subscribe(FrameCaptured, self._on_frame)
    capture.acquire_stream(self.id)
    ctx.on_cleanup(lambda: capture.release_stream(self.id))


def _on_frame(self, event: FrameCaptured):
    image = crop_rgb(event.image, region)
    ...
```

---

## input（全局热键）

### 文件

- [`src/nightreign_overlay/plugins/input/plugin.py`](../../src/nightreign_overlay/plugins/input/plugin.py)
- [`src/nightreign_overlay/plugins/input/api.py`](../../src/nightreign_overlay/plugins/input/api.py)
- [`src/nightreign_overlay/plugins/input/config.py`](../../src/nightreign_overlay/plugins/input/config.py)

### 职责

统一注册/监听全局热键，支持键盘、鼠标侧键、手柄。

### API

```python
class HotkeyApi:
    def register(self, action_id, default, callback) -> None: ...
    def unregister(self, action_id) -> None: ...
    def binding(self, action_id, default) -> HotkeyBinding: ...
    def set_binding(self, action_id, binding) -> None: ...
    def subscribe_capture(self, listener) -> None: ...
    def unsubscribe_capture(self, listener) -> None: ...
    def trigger_for_test(self, device, keys) -> None: ...
```

### 输入处理

- 键盘/鼠标：pynput。
- 手柄：pygame 每 100 ms 轮询；自动扫描连接；触发器/方向键抽象为按钮。
- 忽略鼠标左/右键；防止与正常游戏冲突。

### 匹配规则

后缀匹配：最近按下的 `len(binding.keys)` 个键按规范排序后等于绑定。

```python
def _matches_suffix(binding, pressed):
    return canonical(pressed[-len(binding) :]) == binding
```

### 必须保持的约束

- `HotkeyApi` 在 `on_load()` 注册，但物理监听在 `on_activate()` 启动。
- 录制快捷键时 `subscribe_capture` 隔离活动热键。
- macOS 记录 pynput 实际物理键，不跟随系统 Cmd/Ctrl 交换。
- 前台门控在 `_dispatch()` 中检查；快捷键只在 `input_allowed` 时触发。

---

## crosshair（十字准星）

通用设置中，“十字准星”组位于“截图设置”下方。开启后（默认关闭），在游戏画面正中心显示由两根白线组成的准星；“调整大小”控制线条总长度，“不透明度”可在 20%～100% 之间调整（默认 100%），两项设置均即时生效并保存。

- 准星使用截图设置的[游戏画面区域](automatic-regions.md)：手动标定优先，否则跟随 Windows 自动检测到的游戏客户区。没有可用区域时不显示，移动游戏窗口后无需重新设置准星（手动标定仍是固定坐标）。
- 准星独立于主悬浮窗，始终透明、置顶、鼠标穿透且不抢焦点；即使通用设置选择普通窗口模式，准星也保持这一行为。仍遵循通用设置的前台显示规则。
- 实现见 [`plugins/crosshair/overlay.py`](../../src/nightreign_overlay/plugins/crosshair/overlay.py)：只查询 `CaptureApi.game_client_rect()`，不启动截图流，以游戏画面中心所在屏幕的 DPI 换算位置。

---

## hud（共享悬浮窗）

### 文件

- [`src/nightreign_overlay/plugins/hud/plugin.py`](../../src/nightreign_overlay/plugins/hud/plugin.py)
- [`src/nightreign_overlay/plugins/hud/api.py`](../../src/nightreign_overlay/plugins/hud/api.py)
- [`src/nightreign_overlay/plugins/hud/overlay.py`](../../src/nightreign_overlay/plugins/hud/overlay.py)
- [`src/nightreign_overlay/plugins/hud/config.py`](../../src/nightreign_overlay/plugins/hud/config.py)

### 职责

提供共享 HUD 悬浮窗，多个功能插件向同一窗口贡献组件。

### API

```python
class HudApi:
    def add_widget(self, owner: str, widget: QWidget, order: int = 100) -> str: ...
    def remove_widget(self, token: str) -> None: ...
    def remove_owner(self, owner: str) -> None: ...
```

### HudOverlay

- 继承 `OverlayWindow`。
- 按 `order` 垂直排列组件。
- 组件显隐变化时自动重新布局。
- 组件可实现钩子：`set_hud_scale(scale)`、`set_hud_text_hidden(hidden)`；主状态组件还支持 `set_hud_time_prefix(prefix)`。
- 通用设置 → 主悬浮窗 → 显示现实时间（默认关闭）：在缩圈计时状态文字前显示本机 `HH:mm` 时间，例如 `23:01 - 等待第一天开始`。隐藏文字时也隐藏该前缀。

### HudTimerBar

单条倒计时使用 400 px 基准进度条与阴影文字，并随 HUD 缩放。

### 必须保持的约束

- HUD 关闭时走隐藏流程，不把透明度设为零。
- 插件停用时必须移除自己的 HUD 组件。
- 无组件时 HUD 不显示。

---

## region（区域标定）

### 文件

- [`src/nightreign_overlay/plugins/region/plugin.py`](../../src/nightreign_overlay/plugins/region/plugin.py)
- [`src/nightreign_overlay/plugins/region/api.py`](../../src/nightreign_overlay/plugins/region/api.py)
- [`src/nightreign_overlay/plugins/region/config.py`](../../src/nightreign_overlay/plugins/region/config.py)

### 职责

提供统一的全屏选区对话框、区域持久化、预览窗口。

没有手动数据的区域通过 `CaptureApi.game_client_rect()` 按 16:9 默认 HUD 适配，有手动数据则优先使用。自动坐标不落盘，不增加自动/手动开关，也不拦截原有快捷键。支持范围和清除手动标定的操作见 [自动识别区域](automatic-regions.md)。

### API

```python
class RegionApi:
    def request_region(self, key, label=None, color=None, *, screenshot_path=None) -> QRect | None: ...
    def request_samples(self, targets: Sequence[RegionTarget]) -> dict[str, QImage] | None: ...
    def region(self, key: str) -> QRect | None: ...
    def region_source(self, key: str) -> str | None: ...
    def supports_automatic(self, key: str) -> bool: ...
    def clear_region(self, key: str) -> None: ...
    def show_preview(self, key: str, color: str | None = None) -> bool: ...
    def hide_preview(self) -> None: ...
    def save_region(self, key: str, rect: QRect) -> None: ...
```

### 坐标约定

- 保存：**设备像素**（`local * dpr + screen offset`）。
- 预览：通过 `_pixels_to_logical()` 转回 Qt 逻辑坐标。

### _SelectionDialog 交互

1. 主窗口隐藏，等待 250 ms，使窗口隐藏完成。
2. 冻结屏幕（有权限时）或半透明覆盖层（无权限时）。
3. 用户点击标注按钮 → 拖拽框选 → 调整角/边把手 → 保存/取消。
4. 主窗口恢复。

### RegionStatus

设置页状态部件：显示眼睛图标及手动/自动/等待状态；悬停时预览当前有效区域。支持自动适配的手动区域可单独清除；仅可见时定时刷新状态。

### 必须保持的约束

- 设置页可能在 `region` 激活前构造，`RegionStatus` 每次刷新/悬停都重新查找服务。
- 选区期间 `region_selection` UI 源保持前台门控开放。
- 标定矩形必须为正；保存时检查 width/height > 0。

---

## audio（音频服务）

隐藏基础插件 `audio` 提供 `AudioApi`，基于 QtMultimedia 复用一个延迟创建的播放器。功能插件持有自己的音频配置与调度，播放能力由服务统一提供；新播放替换正在播放的内容。文件缺失、解码失败或后端不可用记录日志，不中断计时。

“设置 → 通用”末尾的“主音量”范围为 0–100%，默认 100%。定长音频、循环音频及试听的实际音量均为各自音量乘以主音量；调整后立即作用于正在播放的音频。循环音频的淡入淡出同样乘以主音量，静音时保留播放和淡入淡出进度。

计时插件的配置、播报时机和清理规则见[计时功能](timers.md)。

## 常见修改场景

| 场景 | 应查看/修改 |
|------|------------|
| 新增截图模式/后端 | `plugins/capture/plugin.py` + `win32.py` |
| 新增输入设备支持 | `plugins/input/plugin.py` |
| 调整 HUD 布局/样式 | `plugins/hud/overlay.py` + `api.py` |
| 修改选区交互 | `plugins/region/plugin.py` `_SelectionDialog` |
| 新增区域预览行为 | `plugins/region/plugin.py` `_RegionPreview` |

[返回功能索引](README.md)
