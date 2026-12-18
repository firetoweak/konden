# konden

konden 是一个在本机运行、长期陪你工作的个人 Agent。

为什么保留同一个助手，又允许人随时切换关注的事情？见[产品定位与设计原则](docs/产品定位.md)。

你可以在同一条对话里随时换话题，也可以从旧书签接着聊。konden 会保留后来发生的更正，能把工作交给分身并行处理，再把结果带回原来的交流。

当前版本在 `main` 上开发。旧版 Bot 的代码和使用说明保留在 [legacy 标签](https://github.com/firetoweak/konden/tree/legacy)。

## 快速开始

在仓库根目录运行下面的命令。首次使用先运行 `setup`，以后只需运行 `start`。

```powershell
# Windows PowerShell
.\scripts\setup.ps1
.\scripts\start.ps1
```

```sh
# macOS / Linux
sh scripts/setup.sh
sh scripts/start.sh
```

打开[本地对话页](http://127.0.0.1:8765)，按提示配置模型或连接 ChatGPT，点击「保存并开始」。首次进入空白主线时，konden 会调用已配置的模型主动打个招呼。刷新页面或新建对话不会重复问候。

### 手机访问

先在电脑上配置好模型。手机和电脑连到同一个可信局域网，在电脑上运行 `.\scripts\start.ps1 --host 0.0.0.0`（macOS / Linux 用 `sh scripts/start.sh --host 0.0.0.0`）。用手机浏览器打开电脑的局域网地址，例如 `http://192.168.1.20:8765/`，用户名为 `konden`，密码见启动终端，每次重启都会更换。连接凭据和 ChatGPT 登录仍需在电脑本机页面管理。

默认只监听本机。`0.0.0.0` 会监听所有 IPv4 网卡，也可以指定电脑的局域网 IPv4 地址只监听该地址。HTTP 不加密密码和对话内容，请勿暴露到公网。

#### 手机实时听写

手机浏览器需要可信的 HTTPS 连接才能录音。先在电脑本机页面[配置豆包听写](docs/模型配置.md#豆包流式语音识别-20)，再停止原服务。准备一个包含服务器证书和私钥的 PEM 文件，证书的 IP 地址须与电脑局域网地址一致。例如在 PowerShell 运行：

```powershell
.\scripts\start.ps1 --host 192.168.1.20 --https "$env:LOCALAPPDATA\konden\tls\192.168.1.20\server.pem"
```

如果使用自己签发的证书，在手机上安装对应的公开 CA 证书。私钥和 `server.pem` 只能留在电脑上。用手机打开 `https://192.168.1.20:8765/`，确认没有证书警告，登录后点麦克风并允许录音。IP 地址变化或证书到期后需要更新证书。

HTTPS 登录用户名为 `konden`。首次启动时在数据目录生成 `lan-password.txt`，终端会显示文件路径。重启沿用同一密码。要沿用之前保存的 HTTPS 密码，可在启动前将原来的 16 位小写十六进制密码单独写入该文件。请限制文件读取权限。明文 HTTP 仍使用每次启动生成的临时密码。

指定具体的局域网 IPv4 地址时，电脑仍可用 [127.0.0.1](http://127.0.0.1:8765/) 或 [localhost](http://localhost:8765/) 免密码访问同一条主线、管理连接和登录 ChatGPT。两个入口共用 `--port` 指定的端口。若使用 `--host 0.0.0.0 --https`，所有地址都使用 HTTPS，无法在同一端口保留本机 HTTP 入口。

konden 可以读写文件、运行命令。请在受信任的环境中使用。

[主线与分身](docs/主线与分身.md) · [模型、搜索与图片生成](docs/模型配置.md) · [文档索引](docs/README.md) · [MIT 许可](LICENSE)
