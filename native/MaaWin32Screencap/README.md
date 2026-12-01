# MaaWin32Screencap 对应源码与重建

运行时使用 `src/nightreign_overlay/plugins/capture/native/MaaWin32Screencap.dll`（Windows x64）。
它基于 MaaWin32Screencap 提交 `b0e45dd8df85df3381b306ea4701eb2e8891d23c`，采用 LGPL-3.0；
许可原文见 [MaaWin32Screencap-LICENSE.txt](../../src/nightreign_overlay/resources/licenses/MaaWin32Screencap-LICENSE.txt)。

- [固定上游完整源码 ZIP](https://codeberg.org/AbyssRei/MaaWin32Screencap/archive/b0e45dd8df85df3381b306ea4701eb2e8891d23c.zip)
- [本项目对应补丁](quiet-capture-logging.patch)：去掉 DXGI 窗口复制与 ScreenDC 重复输出的前台检查警告，
  以及全屏窗口已贴合显示器时的逐帧调试信息。
- [前台激活开关补丁](foreground-activation.patch)：新增 `MaaWSManagerCreateEx`，允许跳过 DXGI 窗口复制和
  ScreenDC 的前台激活尝试（包括连接时的预热）；原 `MaaWSManagerCreate` 保留默认行为。

在 Windows 安装 Visual Studio 2022 C++ Build Tools、带 WinRT 头文件的 Windows SDK、CMake 和 Git。
在本项目根目录解压上游 ZIP 后，用 PowerShell 构建（将 `path/to/maawin32screencap` 替换为实际解压目录）：

```powershell
$source = Resolve-Path 'path/to/maawin32screencap'
$patch = Resolve-Path 'native/MaaWin32Screencap/quiet-capture-logging.patch'
git -C $source init -q
git -C $source apply --unidiff-zero $patch
$patch = Resolve-Path 'native/MaaWin32Screencap/foreground-activation.patch'
git -C $source apply $patch
cmake -S $source -B build/maa-capture -G 'Visual Studio 17 2022' -A x64 -DMWS_ENABLE_FRAMEPOOL=ON -DMWS_BUILD_SAMPLES=OFF
cmake --build build/maa-capture --config Release --parallel
```

产物为 `build/maa-capture/Release/MaaWin32Screencap.dll`。替换运行时 DLL 前核对 x64 架构、
`MaaWSManager*` 导出（含 `MaaWSManagerCreateEx`）及实际取帧（包括 FramePool）。正式分发时保留上游源码入口、两个补丁和许可证。
