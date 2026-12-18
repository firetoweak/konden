# konden

konden 是一个在本机运行、长期陪你工作的个人 Agent。

为什么保留同一个助手，又允许人随时切换关注的事情？见[产品定位与设计原则](docs/产品定位.md)。

你可以在同一条对话里随时换话题，也可以从旧书签接着聊。konden 会保留后来发生的更正，能把工作交给分身并行处理，再把结果带回原来的交流。

当前版本在 `main` 上开发。旧版 Bot 的代码和使用说明保留在 [legacy 标签](https://github.com/firetoweak/konden/tree/legacy)。

收到飞书消息、邮件或 GitHub 变化时，konden 可以按订阅唤醒主线。其他能持续输出 JSON 的 CLI 也可以[登记为事件源](docs/架构/运行/事件入口.md#登记持续输出事件的-cli)。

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

konden 可以读写文件、运行命令。请在受信任的环境中使用。

[主线与分身](docs/主线与分身.md) · [模型、搜索与图片生成](docs/模型配置.md) · [文档索引](docs/README.md) · [MIT 许可](LICENSE)
