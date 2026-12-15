# konden

konden 正在从多 Bot 团队重构为面向一个人的长期 Agent。本阶段只保留可独立验证的内核，旧应用已停止提供启动入口。

## 当前边界

- Session 持续记录输入、决策和动作结果。休眠后可以恢复。Journal 保存运行事实，上下文与模型请求记录各有用途。
- 保留调度、打断、压缩、工具执行、外部执行器和个人记忆能力。调用方负责提供工作区、会话身份和消息出口。
- Web 目录保留对话阅读、草稿与附件组件，可以单独构建。

旧团队管理、群聊投递、一次性子任务和应用装配已移除。主线与分身、注意力书签和便签尚未接入。人的话题切换与 Agent 的执行分派独立演进。

## 验证

在开发环境运行以下检查。进程用例需要准备外部工具，形式化检查需要 Java。

```sh
python scripts/ci.py python smoke
python scripts/ci.py docs web
python scripts/ci.py process
python scripts/ci.py formal
```

[运行语义规约](docs/架构/运行语义规约.md) · [文档索引](docs/README.md) · [MIT License](LICENSE)
