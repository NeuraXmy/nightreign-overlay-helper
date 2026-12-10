# 开发约定与修改检查清单

> 人类开发者与 AI 共用本清单。修改代码前核对相关约束；文档整理按文档规则验证链接与内容，代码变更按影响范围运行测试。

## 架构约束

- [ ] **依赖方向**：Core 不依赖 UI 与插件；插件之间只通过 `api.py` 建立服务契约。
  - *违反后果*：循环导入、测试困难、模块边界混乱。
- [ ] **禁止全局单例**：所有长生命周期对象由 `Application` 持有。
  - *违反后果*：测试 fixture 污染、生命周期不可控。
- [ ] **插件禁止直接导入其它插件实现**：只允许 import 提供方的 `api.py`。
  - *违反后果*：破坏封装，停用插件时产生悬空引用。

## 配置约束

- [ ] **新增配置使用 `ConfigGroup` 声明**，不要直接读写 YAML。
  - *违反后果*：缺少校验、类型不一致、UI 卡片无法绑定。
- [ ] **`ConfigItem.set()` 在 GUI 线程调用**。
  - *违反后果*：Qt 信号跨线程异常、配置写入竞争。
- [ ] **启动加载非法配置时回退默认值并记录 warning；运行时设置与导入应拒绝非法值**，并向调用方报告失败。
  - *违反后果*：启动时配置损坏导致整个应用无法启动。

## 插件生命周期约束

### 新增插件同步清单

新增内置插件时，除了创建 `src/nightreign_overlay/plugins/<plugin_id>/` 及其 `PLUGIN` 导出，还必须同步更新发布资源检查清单：

- 在 [`scripts/check_runtime_resources.py`](../../scripts/check_runtime_resources.py) 的 `EXPECTED_PLUGINS` 中加入插件 ID；这是 Windows 发布构建的运行时插件发现门禁。
- 在 [`tests/plugins/test_unicode_installation.py`](../../tests/plugins/test_unicode_installation.py) 的期望集合中加入插件 ID；这是复制安装目录后验证插件发现和资源加载的测试。
- 在 [`docs/overview.md`](../overview.md) 的插件功能表、对应测试和必要的 i18n／资源清单中补齐记录。

提交前至少运行 `uv run python scripts/check_runtime_resources.py` 和相关插件测试。漏更新上述任一清单会导致发布 CI 的 `Release plugin discovery is incomplete` 失败。

- [ ] **`on_load()` 即使插件禁用也要能安全调用**，只绑定轻量状态。
  - *违反后果*：禁用插件的设置页崩溃。
- [ ] **运行时资源必须走 `ctx.provide / subscribe / on_cleanup`**。
  - *违反后果*：热启停泄漏服务、订阅、定时器、悬浮窗。
- [ ] **`HotkeyApi` 等设置页依赖的服务在 `on_load()` 注册**，物理监听在 `on_activate()` 启动。
  - *违反后果*：设置页构建时找不到服务。

## 截图约束

- [ ] **消费截图先 `subscribe(FrameCaptured)`，再 `acquire_stream(owner)`，清理时 `release_stream(owner)`**。
  - *违反后果*：截图定时器无法正确启停、多消费者重复截图。
- [ ] **`FrameCaptured.image` 是共享只读快照**：禁止原地写像素、修改坐标或把它作为 `QPainter` 的绘制目标。识别和调试需修改画面时，优先用 `crop_rgb()` 取独立小区域；需要 `QImage` 时显式 `copy()`。截图后端必须先脱离原生缓冲区，发布后也不能再复用或修改该图像；不确定输入所有权时使用 `make_frame()` 安全复制。
  - *违反后果*：一个插件会污染其他插件或后续读取的画面；复用原生内存还会导致旧帧损坏。
- [ ] **不要在工作线程读写 Qt 对象**。
  - *违反后果*：崩溃或不可预期行为。
- [ ] **检测失败时重试，不要静默切换截图模式**。
  - *违反后果*：用户配置失效、行为不可预期。

## 热键约束

- [ ] **录制快捷键时通过 `subscribe_capture` 隔离活动热键**。
  - *违反后果*：录制过程中触发业务动作。
- [ ] **macOS 记录 pynput 实际物理键**。
  - *违反后果*：录制和运行时键位不一致。

## 悬浮窗约束

- [ ] **不要直接调用 `show()` / `hide()`，使用 `show_overlay()` / `hide_overlay()`**。
  - *违反后果*：前台门控、自身条件被绕过。
- [ ] **不要用透明度 0 代替隐藏**。
  - *违反后果*：留下不可见顶层窗口、遮挡点击。
- [ ] **子类 `should_be_visible()` 必须以 `and super().should_be_visible()` 结尾**。
  - *违反后果*：前台门控失效。
- [ ] **普通窗口模式豁免前台门控**。
  - *违反后果*：普通窗口下无法交互。

## 区域标定约束

- [ ] **保存区域使用设备像素，预览时转逻辑坐标**。
  - *违反后果*：高 DPI/多屏下坐标错位。
- [ ] **标定期间设置 `_calibrating=True` 暂停检测**。
  - *违反后果*：GUI 线程卡顿、结果覆盖。
- [ ] **设置页状态部件每次刷新/悬停重新查找 `RegionApi`**。
  - *违反后果*：region 未激活时状态页崩溃。

## UI 约束

- [ ] **设置卡片绑定 `ConfigItem`，不使用 qfluentwidgets 自带 `qconfig` 卡片**。
  - *违反后果*：配置写到工作目录 `config/config.json`，与 `settings.yaml` 不同步。
- [ ] **重置位置通过 live window 计算默认坐标并立即写入配置**。
  - *违反后果*：重置后不拖动时下次启动位置不对。
- [ ] **语言切换提示重启生效；主题切换即时应用**。
  - *违反后果*：语言未重启导致界面混用；主题未即时更新导致设置与显示不一致。

## 平台约束

- [ ] **使用平台能力前先检查 `supports_*` 属性**。
  - *违反后果*：macOS 下调用 Windows API 崩溃。
- [ ] **macOS 屏幕录制权限缺失时功能优雅降级**。
  - *违反后果*：region 冻结画面不可信导致错误区域保存。

## 代码风格约束

- [ ] **通过 `ruff check .` 和 `ruff format --check .`**。
  - *违反后果*：CI 失败。
- [ ] **模块/函数/变量 `snake_case`，类 `PascalCase`**。
- [ ] **Qt 信号/槽使用 `camelCase`**（如 `valueChanged`）。
- [ ] **使用 `get_logger(__name__)`，禁止 `print`**。

## 测试约束

- [ ] **核心逻辑变更必须补充单元测试**。
- [ ] **新增或迁移诊断日志、检测报告、故障排查所需的持久化状态或原生辅助程序时，同步检查诊断导出**。更新适用的收集路径或崩溃事件筛选，并补充 ZIP 内容回归测试和[诊断导出说明](../guides/diagnostic-export.md)。
  - 截图自检产生的诊断文件统一写到该次运行的 `capture-tests/<时间>-<编号>/`，导出会递归收集该目录，新文件无需登记文件名。原子写入的临时文件以 `.tmp` 结尾。目录只存放供反馈使用的诊断数据。
- [ ] **Qt 测试在 `QT_QPA_PLATFORM=offscreen` 下通过**。
- [ ] **Qt 页面与线程在测试结束前明确清理；修改全局主题的测试使用独立子进程**。遇到 Python 原生崩溃时保留 `faulthandler` 堆栈并检查前序资源释放，不能以单次重跑通过代替修复，详见 [原生崩溃与全局主题测试](testing/README.md#python-原生崩溃与全局主题测试)。
- [ ] **功能变更提交前，只运行受影响功能及调用方的 pytest 用例，并执行 `ruff check`、`ruff format --check` 和 `git diff --check`**。在 macOS 上可跳过依赖 Windows 的用例。仅文档变更检查 UTF-8、相对链接、索引及 `git diff --check`。
- [ ] **全量默认回归仅在发布版本前运行**。默认回归中的四段血条生产录像使用简化版。血条检测部分（算法、模型、参数、标定几何及相关样本）修改时，额外运行 `pytest benchmark/benchmark_hp_production.py -m benchmark -q`，详见 [测试策略](testing/README.md)。

## i18n 约束

- [ ] **保证插件 `zh_CN` 词条完整，核心 UI 与地图名称表覆盖全部正式语言**。
  - *违反后果*：其他语言回退显示键名，用户界面异常。
- [ ] **新增词条先写 `zh_CN.yaml`**，需要时再补充其它语言。
- [ ] **插件词条使用 `ctx.tr()`，核心词条使用 `tr()`**。

[返回开发维护](README.md)
