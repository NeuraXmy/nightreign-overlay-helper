# Gitee Release 镜像配置

Gitee 仓库用于历史版本下载，只维护 Release、更新日志和附件，不推送 GitHub 源码或提交历史。Gitee 仅上传程序，不上传对应源码 ZIP；GitHub Release 继续保留程序和源码附件，镜像正文提供同版本源码的直达链接。

## 首次配置

1. 在 Gitee 创建**公开仓库**，默认地址为 `NeuraXmy/nightreign-overlay-helper`。创建时勾选初始化 README，确保存在默认分支和至少一个提交。Gitee 的 Release 必须绑定 tag；同步脚本基于 Gitee 自身默认分支的初始提交创建 tag，不同步 GitHub 源码。不要使用依赖访问者登录的私有仓库。
2. 在 Gitee 的个人设置中创建私人令牌，授权访问该仓库和管理 Release／上传附件所需的 `projects` 权限。令牌拥有者必须具有仓库发布权限。检查 Gitee 账户、单附件大小和仓库配额是否能容纳实际程序分卷。
3. 在 GitHub 仓库 **Settings → Secrets and variables → Actions → Secrets** 添加 `GITEE_TOKEN`。令牌只由发布任务读取，不能提交进仓库或写入应用配置。
4. 在同一页面的 **Variables** 添加 `GITEE_REPO`，值为 `NeuraXmy/nightreign-overlay-helper`（不要包含域名或协议）。该值用于 Actions 同步。
5. 工作流进入默认分支后，在 **Actions → Sync Release to Gitee → Run workflow** 输入 `v1.0.1`，将已有正式版补齐到镜像。对其他历史正式版逐个执行，确保应用内从 v1.0.1 起的日志齐全。

## 自动发布和补同步

手动发布默认也同步开发版，保留上游预发布标记；tag 自动发布仍仅同步正式版。Actions 不可用时，
按 [手动发布与三站同步](manual-release.md) 读取本地凭据并执行相同脚本。

推送版本 tag 后，`Release Windows ZIP` 完成验证、构建和 GitHub Release 发布，再调用 [`Sync Release to Gitee`](../../../.github/workflows/sync-gitee.yml)。同步读取已发布的 GitHub Release 标题、正文、预发布状态，只下载并核对程序 ZIP。程序不超过 50 MiB 时直接上传；超过时按原始字节拆成最多 50 MiB 的 `.zip.001`、`.zip.002` 等分卷，生成 `.zip.manifest.json`（完整文件名、总大小、完整 ZIP 及各分卷 SHA-256），再上传并核对附件大小。清单最后上传。

GitHub 发布成功但镜像失败时，GitHub Release 保留可用，Actions 会明确显示镜像任务失败。配置好凭据、权限或配额后，手动运行同步 workflow，填写原 tag 即可重试，无需重建程序。相同名称和大小的附件跳过；同名而大小不符的附件会被替换。手动修改 GitHub Release 正文后，也通过此入口重新同步。

同步不会复制 GitHub tag 对应的源码提交到 Gitee。因此 Gitee 自动生成的“源码”归档只是镜像仓库初始内容，**实际对应源码应从 GitHub 同版本 Release 下载 `<tag>-sources.zip` 附件**。

## 上传日志与网络诊断

每个附件上传时记录名称、大小和超时，每 15 秒输出已发送比例、数据量、平均速度和当前速度。结束时记录 curl 退出码、HTTP 状态、远端 IP、DNS／TCP／TLS／开始传输／首次响应及总耗时、发送字节数与平均上传速度。日志使用 UTC 时间，不输出令牌、请求表单或服务端正文。正常同步保留单附件 30 分钟超时。

上传停滞时，在 **Actions → Sync Release to Gitee → Run workflow** 填写已有 GitHub tag，勾选 `diagnostic`。诊断仍从 GitHub Runner 实际上传同一程序分卷，但目标是独立的 `<tag>-uploadcheck-<run-id>` 临时预发布页，不会跳过已有正式附件或替换正式版。诊断的单附件超时为 300 秒；无论成功还是失败，工作流的清理步骤都会删除临时 Release 及其附件（镜像仓库生成的 tag 保留）。若任务被强制终止导致清理未执行，可按日志中的临时 tag 手动删除对应 Release。

判断方法：连接／TLS 耗时高表示建立连接慢；连接迅速但已发送字节持续不增长，表示上传链路或服务端接收停滞；发送达到 100% 后迟迟没有最终响应，表示请求体已发送、仍在等待服务端处理。HTTP 403／429 与持续低速是不同的问题；HTTP `000` 表示未收到最终 HTTP 状态，需结合 curl 退出码和发送字节判断。诊断不会自动改变分卷大小、网络协议或增加重试，以免干扰首次观测。

手动运行时可通过 `runner` 选择 `ubuntu-latest`、`ubuntu-24.04-arm`、`windows-2022` 或 `macos-15`，配合 `diagnostic` 比较 GitHub 官方托管环境的上传速度。工作流记录系统、架构和 curl 版本；各次运行使用独立临时 Release。正常自动同步默认使用 `windows-2022`；单附件超时为 30 分钟，整个任务超时为 120 分钟。50 MiB 按本次 Windows 实测约 45 KiB/s 估算需约 19 分钟，完整程序仍需约 73 分钟；后续速度会随网络变化。GitHub 官方说明 Windows／Ubuntu 托管在 Azure，macOS 使用独立的 macOS 云；选择系统不等于选择地区，也不保证某个标签的网络速度始终更快。

## 手动下载分卷

下载同版本全部 `.zip.001`、`.zip.002` 等分卷至同一目录，不要直接解压单个分卷。在 Windows 命令提示符 **cmd** 中运行（将版本替换为实际 tag）：

```bat
copy /b "nightreign-overlay-helper-v1.0.1-windows-x64.zip.???" "nightreign-overlay-helper-v1.0.1-windows-x64.zip"
certutil -hashfile "nightreign-overlay-helper-v1.0.1-windows-x64.zip" SHA256
```

将结果与 `.manifest.json` 的顶层 `sha256` 比较，一致后完整解压。分卷只是将原 ZIP 按字节切开，合并后与 GitHub 原始 ZIP 完全一致；不是需要密码或特定压缩软件的压缩分卷。

[CNB](cnb-sync.md) | [Release guide](README.md)
