# konden

konden 是一个在本机运行、长期陪你工作的个人 Agent。

你可以在同一条对话里随时换话题，也可以从任意消息另开话题。konden 会保留后来发生的更正，能把工作交给分身并行处理，再把结果带回原来的交流。

当前版本在 `main` 上开发。旧版 Bot 的代码和使用说明保留在 [legacy 标签](https://github.com/firetoweak/konden/tree/legacy)。

想了解为什么这样设计，从[产品定位](docs/产品定位.md)读起。[架构总览](docs/架构/总览.md)用一次会场改期解释各部分如何配合。更多专题见[文档目录](docs/README.md)。

## 快速开始

| 本机运行平台 | Web 版 | 桌面版 |
| --- | --- | --- |
| Windows x64 | 支持 | 支持 |
| macOS（Apple Silicon） | 支持 | 不支持 |
| Linux x64 | 支持 | 不支持 |

### Windows x64

安装 Git 后在 PowerShell 中运行以下命令。已有源码时直接在仓库根目录执行最后一行。

```powershell
git clone https://github.com/firetoweak/konden.git
cd konden
.\scripts\setup.ps1
```

安装脚本会准备 Python、Node.js、界面和 Electron，创建桌面快捷方式。双击 **Konden** 或在仓库根目录运行 `.\scripts\start.ps1`。关闭窗口时，本次启动的本机服务随之退出。默认自动分配空闲端口。

在桌面端打开「工作面板」，你和 Konden 可以直接查看和操作同一批标签。也可以让它主动打开网页、在后台查资料、切换或关闭标签。打开「实时协作」后，点击、切换标签等变化会带上当前画面和可操作元素通知 Konden，无需每次补发一句话。可单独暂停工作区感知、关闭播报，或打开麦克风连续说话。点击「结束」退出，刷新应用或重启后默认关闭。

只用浏览器时，可以用 `.\scripts\setup.ps1 -Web` 跳过桌面安装。运行 `.\scripts\start.ps1 -Web` 后打开[本地对话页](http://127.0.0.1:8765)。局域网和 HTTPS 参数放在 `-Web` 后。桌面和 Web 默认共用用户目录下的 `.konden`，切换前先退出原实例。旧桌面试验版的数据目录不会自动迁移。

### macOS（Apple Silicon）和 Linux x64 的 Web 版

在仓库根目录执行以下命令。首次使用时运行 `setup.sh`，以后只需运行 `start.sh`，然后在浏览器中打开[本地对话页](http://127.0.0.1:8765)。

```sh
sh scripts/setup.sh
sh scripts/start.sh
```

### 首次使用

首次对当前数据目录运行 `setup` 会尝试安装 Chrome、AnyMD、[OfficeCLI](https://github.com/iOfficeAI/OfficeCLI) 和两份 Skill。以后只准备仍登记的 MCP，保留停用状态。`start` 不安装扩展。已有用户升级后请运行一次 `setup`。

在项目 Python 环境运行 `python -m scripts.extensions list` 查看登记，使用 `python -m scripts.extensions remove chrome` 卸载两个浏览器入口。操作可换为 `install`、`disable`、`enable`，包名可换为 `anymd`、`officecli`、`web-research`、`konden-guide`。也可在对话里要求助手提交卸载申请。卸载对当前数据目录生效，保留共享运行文件和浏览器登录资料。

在桌面窗口或[本地对话页](http://127.0.0.1:8765)按提示配置模型或连接 ChatGPT，点击「保存并开始」。首次进入空白主线时，konden 会得知这是你们第一次见面，自行决定如何开场。刷新页面或新建对话不会重复触发。

主线、内我和分身共享人格（SOUL），只有内我能根据经历调整它。主线和内我共同维护长期记忆（MEMORY）。分身接到委派时，从自己的任务、工作目录和随附材料开始，不复制主线对话和已加载的工具。需要背景时，分身可以直接查阅记忆和过往经历。休息后仍可以向原分身追问。

此版本不迁移旧版分身会话和记忆。试用时请使用新的数据目录，保留原目录供旧版本使用。

主线回复用户后可以直接探索自己的想法或休息，也可以用记忆工具把没想完的问题留在记忆里，写入记忆不会自动安排唤醒。内我可以委派分身研究问题、维护[个人工具目录](docs/架构/多智能体/工作目录.md#个人工具目录)里的程序，再把有价值的成果告诉主线。内我自行安排下一次回顾，到点主线及其分身没有新经历时按原间隔（最长 3 小时）顺延。在「设置」的「长期记忆」中可以查看 MEMORY 正文和修订出处、直接编辑或请内我立即回顾。「节律与计划」管理主线的安排。

konden 可以读写文件、运行命令。请在受信任的环境中使用。

[MIT 许可](LICENSE)
