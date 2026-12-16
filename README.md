# konden

konden 正在从多 Bot 团队重构为面向一个人的长期 Agent。当前提供可嵌入的主线入口，旧应用已停止提供启动入口。

## 当前边界

- Session 持续记录输入、决策和动作结果。休眠后可以恢复。Journal 保存运行事实，上下文与模型请求记录各有用途。
- 保留调度、打断、压缩、工具执行、外部执行器和个人记忆能力。主线入口负责绑定身份和目录，调用方提供模型与消息出口。
- Web 目录保留对话阅读、草稿与附件组件，可以单独构建。

旧团队管理、群聊投递、一次性子任务和应用装配已移除。注意力书签和便签尚未接入。人的话题切换与 Agent 的执行分派独立演进。

## 主线入口

在异步宿主中使用 [open_main_session](konden/assistant/main.py)。传入 `KondenHome`、`AssistantConfig` 和接收回复的函数。

```python
from konden.assistant.main import open_main_session

async def run(home, config, sink):
    async with open_main_session(home, config, sink) as main:
        await main.send("先记住青柠", delivery_id="first")
        await main.wait_idle()
        await main.send("换个话题，明天的会议怎么安排？", delivery_id="meeting")
        await main.wait_idle()
```

每条新消息使用独立的 `delivery_id`，重试沿用原值。`send` 返回时输入已接纳，回复通过 `sink(session_id, output_id, text)` 送出。接收方按会话和输出 ID 去重，断连后可能补投。`wait_idle` 只等本地推进停下，也会抛出推进错误。交互宿主可以在等待期间继续接收输入。

首次打开时在数据根下创建 `workspace`。后续按 Journal 恢复目录。一个数据根同时只允许一个宿主持有，退出上下文后旧入口失效。重新打开会继续待处理的输入，已休眠的主线等待新消息。

## 并行委派

主线可以自己执行，也可以调用 `fork(task)`。每次委派创建独立 Session 和空工作目录，返回地址及路径。主线为第一级，第二级可以继续委派，第三级没有 `fork`。外部执行器不计入层级。

分身的首个请求以发起委派的模型请求消息为前缀，再追加委派内容和自己的观察。主线后续的新消息不会自动进入分身。当前可用工具随身份和权限变化，消息前缀一致不保证供应商缓存命中。

只有主线使用 `send_message` 和 `ask_user`。会话之间通过 `send(target, text)` 发送消息，地址来自委派或来信。分身用它向父级回报，具体向谁交流由模型决定。`rest` 只表示休眠，用户换话题和分身休眠都不会自动发送结果。主线的 `wait_idle()` 不等待分身。

## 验证

在开发环境运行以下检查。进程用例需要准备外部工具，形式化检查需要 Java。

```sh
python scripts/ci.py python smoke
python scripts/ci.py docs web
python scripts/ci.py process
python scripts/ci.py formal
```

[运行语义规约](docs/架构/运行语义规约.md) · [文档索引](docs/README.md) · [MIT License](LICENSE)
