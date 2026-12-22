# konden

konden 是一个在本机运行、长期陪你工作的个人 Agent。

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

打开[本地对话页](http://127.0.0.1:8765)，按提示配置模型或连接 ChatGPT，点击「保存并开始」。首次进入空白主线时，konden 会得知这是你们第一次见面，自行决定如何开场。刷新页面或新建对话不会重复触发。

主线和内我共同维护一份长期记忆，普通分身只能读取。新建时写入初始性格与相处意图，不预置随机兴趣，由首次见面与日常相处逐渐长出对用户的认识、延伸关注与定期回顾节奏。主线回复用户后可以自选活动或直接休息，也可以把没想完的问题留在记忆里。留题不会自动安排唤醒。在「设置」的「长期记忆」与「节律与计划」中可以查看正文、修订出处，并随时直接编辑、暂停或删除安排。

konden 可以读写文件、运行命令。请在受信任的环境中使用。

[MIT 许可](LICENSE)
