# 启动与生命周期

## 职责

管理应用从进程启动到退出的完整生命周期，包括命令行解析、单实例锁、核心服务构造、插件加载、主窗口与托盘显示、有序退出与重启。

Windows 启动时默认让 NumPy 的 OpenBLAS 使用 1 个线程，以减少线程相关的专用内存提交；用户已有的 OpenBLAS、GOTO 或 OpenMP 线程环境设置优先。OpenCV 的并行度独立设置：获得单实例锁后、创建应用和检测工作线程前，仅当 OpenCV 报告的初始线程数超过 8 时，将其上限设为 8；初始值不超过 8 则保持不变。启动日志记录初始值与生效值。此设置不改变 ONNX Runtime 的线程数。

## 关键文件

| 文件 | 职责 |
|------|------|
| [`src/nightreign_overlay/__main__.py`](../../src/nightreign_overlay/__main__.py) | Windows 管理员权限检查、在 Qt/NumPy 导入前配置 OpenBLAS 默认并行度并记录启动标记、屏蔽 qfluentwidgets 启动横幅，调用 `app.run()` |
| [`src/nightreign_overlay/platforms/elevation.py`](../../src/nightreign_overlay/platforms/elevation.py) | 使用 Windows UAC 请求管理员权限，处理取消与启动失败 |
| [`src/nightreign_overlay/platforms/shell.py`](../../src/nightreign_overlay/platforms/shell.py) | 在 Qt 创建窗口前设置稳定的 Windows 任务栏 AppUserModelID |
| [`src/nightreign_overlay/app.py`](../../src/nightreign_overlay/app.py) | `Application` 类：构造所有长生命周期对象、连接信号、启动、退出、重启 |
| [`src/nightreign_overlay/meta.py`](../../src/nightreign_overlay/meta.py) | 应用常量：ID、名称、版本、游戏窗口标题 |
| [`src/nightreign_overlay/core/single_instance.py`](../../src/nightreign_overlay/core/single_instance.py) | 单实例锁 |

## 启动调用链

```
__main__.main()
  ├─ ensure_administrator()    # Windows 未提权时请求 UAC，交接成功或失败后退出原进程
  ├─ parse_args(argv) → --minimized, --data-dir, --debug
  ├─ setup_logging(log_dir(), level) → 记录带版本和 PID 的 `=== Launching ... ===`
  ├─ 开启崩溃记录，导入 Qt UI 与应用模块
  └─ app.run(argv, args)
       ├─ configure_taskbar_identity()  # Windows AppUserModelID，早于任何 Qt 窗口
       ├─ QApplication 创建
       ├─ SingleInstance(APP_ID).acquire()
       │     └─ 若已存在实例：发送激活信号并退出
       ├─ 限制 OpenCV 初始并行度（最多 8 线程）
       └─ Application(qt_app, instance, args)
            ├─ ConfigStore(settings_file())
            ├─ AppConfig 绑定
            ├─ create_backend() → PlatformBackend
            ├─ 应用 Windows CPU 核心分配（仅选用效率核心时修改当前进程）
            ├─ 翻译初始化 + 主题应用
            ├─ EventBus / ServiceRegistry
            ├─ GameWindowMonitor(backend, events)
            ├─ OverlayManager(backend, config, game_monitor)
            │     └─ ForegroundPolicy(config, monitor)
            ├─ 注册核心服务：PlatformBackend, AppConfig, GameWindowMonitor, ForegroundPolicy, OverlayManager
            ├─ PluginManager(...)
            │     ├─ discover()   扫描内置插件
            │     └─ load_all()   拓扑排序并 on_load()
            ├─ MainWindow(...)
            └─ TrayIcon(window)
                 └─ 连接信号
```

日志中的 `=== Launching ... ===` 标记本次进程开始启动，而不是启动完成。它在提权交接后、导入 Qt UI 和检查单实例前记录；重复打开程序时，可用 PID 区分启动尝试，再看后续是否正常启动或只唤醒了已有实例。

「设置 → 高级 → CPU 核心分配」在 Windows 上可用，默认为「系统默认」。更改后须重启；助手在加载插件前应用该设置。切回「系统默认」后，新进程不会应用上一进程的 CPU 集合，也不会重置外部工具的调度规则。失败时仍正常启动，设置页显示本次启动结果。详见[平台抽象](platform.md#windowsbackend)。

## Application.start()

Windows 任务栏使用稳定的 `NeuraXmy.NightreignOverlayHelper` 进程标识，源码和打包入口共用，
不随版本号变化。它与 Qt 应用名称、托盘图标属于不同设置。Qt 应用和主窗口均设置
`resources/icons/app.ico`；PyInstaller 也将同一 ICO 嵌入 EXE。该文件包含 16、20、24、32、
40、48、64、128、256 像素档位，覆盖任务栏、窗口切换及不同 DPI 的图标需求。
任务栏身份设置失败时记录警告，应用继续启动。Windows 实机验收需分别检查源码启动、
打包启动、最小化恢复以及任务栏图标；旧固定快捷方式可能需要取消固定后重新固定。

Windows 默认以管理员权限运行，以满足联机延迟 ETW 的要求。打包 EXE 使用 `uac_admin=True` 启动清单；源码入口（`python main.py`、`python -m nightreign_overlay`）在构造 Qt 界面、创建单实例锁和启动插件前，通过 `ShellExecuteW("runas")` 请求提权。保留原 Python 启动参数、应用参数和工作目录。已提权进程直接继续，macOS 不请求提权。用户取消 UAC 或交接失败时显示说明并退出，不启动无权限实例。

```
start()
  ├─ game_monitor.start()      # 启动前台轮询
  ├─ plugins.start()           # 按依赖顺序激活已启用插件
  ├─ tray.show()               # 若系统托盘可用
  └─ window.show()             # 未最小化时显示主界面
```

主窗口首次可见时，通过 `CaptureSetupApi` 提示一次截图方法检测；托盘最小化启动时延后到打开主窗口。用户确认后执行独立 D3D12 检测并保存固定截图方法；未检测的默认方法及检测失败回退均为 mss。记录提示状态后不再每次启动弹出。详见[基础截图能力](../features/infrastructure.md#capture截图引擎)。

## Application.quit() / restart()

```
quit()
  ├─ window.prepare_quit()     # 标记 _quitting=True，后续 closeEvent 接受
  ├─ _shutdown()
  │     ├─ plugins.shutdown()
  │     ├─ game_monitor.stop()
  │     ├─ tray.hide()
  │     └─ store.flush()
  └─ qt_app.quit()

restart()
  ├─ _shutdown()
  ├─ instance.release()        # 必须先释放单实例锁
  ├─ QProcess.startDetached(program, arguments, cwd)
  ├─ window.prepare_quit()
  └─ qt_app.quit()
```

## 信号连接

| 信号 | 含义 |
|------|------|
| `SingleInstance.activationRequested` | 单实例激活 → `window.bring_to_front()` |
| `OverlayManager.mainWindowRequested` | 悬浮窗右键“打开主界面” |
| `OverlayManager.mainWindowHideRequested` | 区域标定前隐藏主窗口 |
| `OverlayManager.mainWindowShowRequested` | 区域标定后恢复主窗口 |
| `OverlayManager.quitRequested` | 悬浮窗右键“退出” |
| `MainWindow.hiddenToTray` | 主窗口被隐藏到托盘 |
| `MainWindow.quitRequested` | 主窗口显式退出 |
| `SettingsPage.restartRequested` | 语言等需要重启生效的设置变更 |

## 必须保持的约束

- `Application` 持有所有长生命周期对象；禁止再引入全局单例。
- 单实例锁在 `restart()` 前必须释放，否则新进程只会激活旧进程。
- 主窗口普通关闭事件统一改为隐藏到托盘；只有 `_quitting=True` 时才接受关闭。

## 推荐做法：新增一个启动时需要的长生命周期对象

1. 在 `Application.__init__` 中创建。
2. 若对象需要被插件使用，通过 `self.services.register(ApiClass, instance)` 注册。
3. 若对象需要周期运行，在 `start()` 中启动，在 `_shutdown()` 中停止。
4. 若对象持有资源，在 `_shutdown()` 中释放或添加 cleanup 回调。

## 常见修改场景

| 场景 | 应修改位置 |
|------|-----------|
| 新增命令行参数 | `__main__.parse_args()` |
| 新增核心级服务 | `Application.__init__` + `start()`/`_shutdown()` |
| 修改退出顺序 | `Application._shutdown()` |
| 修改主窗口关闭行为 | `MainWindow.closeEvent()`（见 [UI 层](ui.md)） |

[返回架构索引](README.md)
