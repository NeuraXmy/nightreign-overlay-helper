# 日志与调试图片打包

入口位于「关于 → 问题反馈」。弹窗支持填写可选的问题描述、多次选择附加图片，以及移除所选附件。点击「导出 ZIP」后在后台线程打包，完成后显示文件路径和「打开所在目录」按钮，用户自行将 ZIP 附在问题反馈中。

输出路径为 `user_data_dir()/reports/diagnostics_{datetime}.zip`，时间精确至微秒。导出仅生成本地文件，不会自动上传。

## 诊断提示

主界面右上角会提示需要处理的故障，例如配置读取失败、联机组件不可用或截图后端连续失败，也会提示手动地图识别和音频试听失败。窗口隐藏或最小化时，提示在重新打开后合并展示。相同提示在显示期间或 30 秒内合并。

游戏尚未启动、手柄未连接、画面没有可识别目标等情况不会触发错误弹窗。后台识别、音频和输入的重复故障在应用日志中记录首次失败及恢复；短时间反复失败时进行限频。手动更新和诊断导出失败在各自的界面显示。

## 压缩包内容

| 路径 | 内容 |
|---|---|
| `problem.txt` | UTF-8 问题描述，未填写时为空 |
| `settings.yaml` | 点击导出时的应用和已注册插件设置快照，包含生效的默认值、未落盘的修改、插件开关、截图设置、标定区域和快捷键；不复制原始设置文件里的未知键 |
| `logs/` | 用户数据目录中的现有日志，包括轮转日志 |
| `crashes/python-fatal-*.log` | 致命错误的 Python 线程栈，或传出应用入口的未处理 Python 异常；仅导出非空文件 |
| `crashes/python-fatal-*.json` | 与上述日志同名的运行元数据，包括运行 ID、进程号、UTC 启动时间、助手及 Python 版本 |
| `crashes/windows-application-errors.json` | Windows 应用日志中最近 14 天最多 20 条相关崩溃摘要，覆盖本工具、游戏、联机辅助程序、截图探针和音频采集辅助程序的 Application Error（事件 1000） |
| `crashes/native/*.dmp` | Windows 原生小型崩溃转储。用户勾选后导出，最多 5 份，合计最多 128 MiB |
| `debug/` | 当前保留的调试图片与对应 JSON，保留原有子目录结构 |
| `capture-tests/<时间>-<编号>/` | 递归收集每次截图自检留存的 `native.log`、`report.json` 和校验失败时保存的 `rejected-*.jpg` 等文件，跳过 `.tmp`。探针提前退出时也会收集已生成的文件 |
| `p2p_helper/identity/` | 联机辅助程序的恢复事务、停止记录、状态、客户端租约、请求与结果 JSON，包含根目录及两个匹配槽；跳过锁和临时文件 |
| `commendations/` | 独立数据目录下的点赞事务 JSON，用于排查发送结果和冷却状态。常规 Windows 安装的同类记录位于 `p2p_helper/identity/commendations/` |
| `attachments/001_{filename}` | 用户主动选择的图片，原文件内容保持不变，序号避免同名覆盖 |
| `manifest.json` | 应用版本、操作系统、Python 版本、导出时间、文件清单及打包时已被清理的文件清单 |

导出仅收集表中的项目。设置、日志和堆栈可能含本机路径，联机记录可能含账号标识，截图自检失败样本可能拍到桌面或其他窗口，小型转储也可能包含内存片段和本机路径。请在发送前检查。图片按原格式保存，避免再次有损编码；JPEG、PNG、WebP、GIF 直接存入 ZIP，其余文件使用 DEFLATE 压缩。文件流式写入，不一次性读取所有日志和图片。

打包开始前刷新日志缓冲。导出基于收集时已有的文件，不暂停检测；期间产生的新图片可能需下次导出才能收集。若自动保留策略在打包过程中删除文件，则跳过该文件，并在完成提示及 `manifest.json` 中记录。若用户主动添加的图片丢失、损坏或无法读取，或输出磁盘写入失败，显示错误并保留输入，允许修改后重试。

先写入同目录临时文件，ZIP 完成后才发布最终文件；失败会清理临时文件并保留原目标文件。打包期间禁用重复提交和关闭弹窗，压缩任务不访问 Qt 控件。日志或调试目录不存在时仍可导出问题描述和附件。目录中的符号链接及指向用户数据目录外的目录链接不自动收集。

「保存调试图片」开关仅控制后续截图保存，不影响导出已有图片。各检测结果的保留策略见 [调试图片](debug-images.md)。导出包不会自动清理，用户可自行删除 `reports/` 下已发送的 ZIP。

## 闪退后怎么反馈

重开辅助工具后直接导出，最好填写故障时间，以及退出的是游戏、辅助工具还是两者。设置快照反映**导出当时**的设置，若为了复测临时改过开关，请在描述里注明。

- 重开后，主窗口右上角会显示最近一份尚未提示的致命错误及反馈入口。托盘启动时等主窗口打开后提示。提示显示后，同一份记录仍会随诊断 ZIP 导出。

- 辅助工具启动时启用 Python `faulthandler`，使用独立文件保存可捕获的致命信号和线程堆栈，保留最近最多 10 份。正常退出不留下空文件；被强制结束、系统断电或部分原生故障不一定留下 Python 堆栈。
- Windows 崩溃摘要记录 UTC 时间、故障应用、模块名、异常代码及可用版本、偏移和进程号，不导出机器名、用户 ID、程序安装路径或其它应用的事件。`status: ok` 且列表为空表示未找到匹配记录；`unavailable` 表示无法读取，不影响其它文件导出。故障模块和 Python 堆栈需结合应用日志判断，不能保证直接给出根因。
- Windows 正式打包版启动时为 `nightreign-overlay-helper.exe` 配置 WER LocalDumps，默认位置为 `%APPDATA%/NightreignOverlayHelper/crashes/native/`，由 Windows 保留最近 5 份小型转储。配置存放在每个 EXE 对应的 HKLM 子键，已有的该 EXE 专属策略保留。源码启动和自定义数据目录运行不会写入该策略。采集在故障发生时由 Windows 执行，没有常驻采集线程。配置状态写入应用日志。强制结束、断电、自动调试或系统策略可能使转储无法生成。更多限制见 [Microsoft WER LocalDumps](https://learn.microsoft.com/windows/win32/wer/collecting-user-mode-dumps)。

## 实现与验证

联机记录从实际恢复目录读取，默认位于 `%LOCALAPPDATA%/NightreignOverlayHelper/identity/`，与漫游目录中的应用日志分开。隔离运行时使用 `NROH_DATA_DIR` 下的 `identity/`。这些 JSON 可能包含 Steam ID 和事务信息；不收集 Steam 登录缓存、Cookie 或辅助程序二进制。普通 P2P 辅助程序的 PID、状态变化与 ETW 状态也写入应用日志。导出期间不停止辅助程序，文件可能来自不同的状态更新时间。

- [`core/diagnostics.py`](../../src/nightreign_overlay/core/diagnostics.py)：不依赖 UI 的 ZIP 生成逻辑。
- [`core/crash_diagnostics.py`](../../src/nightreign_overlay/core/crash_diagnostics.py)：保留致命错误堆栈，并在导出时读取 Windows 应用崩溃摘要。
- [`ui/components/diagnostic_export.py`](../../src/nightreign_overlay/ui/components/diagnostic_export.py)：描述、附件选择及线程池后台导出。
- [`ui/pages/about.py`](../../src/nightreign_overlay/ui/pages/about.py)：问题反馈入口。

```bash
python -m pytest tests/core/test_diagnostics.py tests/core/test_crash_diagnostics.py tests/ui/test_diagnostic_export.py -q
```

回归覆盖真实 ZIP 内容及 CRC、中文描述和同名附件、元数据与图片字节保持、缺少诊断目录、保留策略删除文件、无效附件、写入失败清理，设置快照与未知键排除、致命子进程堆栈及 Windows 事件筛选，以及界面的后台执行、重复提交保护、失败重试和关于页入口。

Windows 发布验收可在隔离环境中使用与发布入口相同的打包方式，将测试专用原生异常触发点分别放在界面初始化前和工作线程内。每次运行确认应用日志的 WER 配置状态和系统事件，检查转储的 PID 与对应运行的 UTC 启动时间，并在 WinDbg 中用 `!analyze -v`、`.ecxr` 和 `k` 核对异常线程及原生调用栈。调试时保留与发布版本匹配的 EXE、DLL 和可取得的符号。最后验证反馈默认排除转储、勾选后能导出并打开，以及 WER 无法采集时仍能导出文本证据。

[返回指南索引](README.md)
