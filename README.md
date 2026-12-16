# konden

konden 正在从多 Bot 团队重构为面向一个人的长期 Agent。当前提供本地主线对话页和可嵌入的主线入口。

## 当前边界

- Session 持续记录输入、决策和动作结果。休眠后可以恢复。Journal 保存运行事实，上下文与模型请求记录各有用途。
- 保留调度、打断、压缩、工具执行、外部执行器和个人记忆能力。主线入口负责绑定身份和目录，调用方提供模型与消息出口。
- Web 支持文本对话、查看历史、手动书签和从旧位置继续。

旧团队管理、群聊投递、一次性子任务和应用装配已移除。人的话题切换与 Agent 的执行分派独立演进。

## 本地对话页

准备好 Python 开发环境和模型连接后，在仓库根目录运行以下命令。

```sh
npm --prefix web ci
npm --prefix web run build
python -m konden.web
```

打开 [本地对话页](http://127.0.0.1:8765)。默认使用 Konden 数据根中的模型配置和连接。用 `--home` 选择独立数据目录，`--model` 指定模型，`--connections` 指向连接配置，`--port` 更改端口。此入口只监听本机，使用真实工具及工作目录，只在受信任的本地环境运行。

- 打开页面时先显示主线留下的便签。收起后可从顶部重新打开，在对话里回应。主线更新或清空便签，收起便签不会发送消息或授权。
- 自然换话题直接接着聊。浏览历史、打开书签、写草稿或刷新都不会自动保存书签。回看时可直接返回原处。
- 在别处发出第一条消息，原位置自动保存一次。页面沿选中的路径显示，主线保留后续更改。旧工作的迟到答复追加到原交流。
- 书签跟随主线持久化，移除入口不删除消息。回看的位置和草稿保存在当前浏览器。模型可在发送回复时用 `bookmark` 收藏该条消息。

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

主线思考中可直接再次调用 `send`。新消息先入账时，主线放弃尚未提交的决策，带着全部未处理的用户消息重新判断。旧决策先提交时，已发出的命令和分身继续运行。重复投递和分身回报都不会抢占主线。

首次打开时在数据根下创建 `workspace`。后续按 Journal 恢复目录。一个数据根同时只允许一个宿主持有，退出上下文后旧入口失效。重新打开会继续待处理的输入，已休眠的主线等待新消息。

## 并行委派

主线可以自己执行，也可以调用 `fork(task)`。每次委派创建独立 Session 和空工作目录，返回地址及路径。主线为第一级。三级都能看到 `fork`，第三级调用时会收到深度限制说明。外部执行器不计入层级。

分身的首个请求以发起委派的模型请求消息为前缀，再追加委派内容和自己的观察。主线后续的新消息不会自动进入分身。分身沿用分叉时的系统提示和已加载工具清单，在自己的工作区重新绑定工具。各自后续加载的工具独立变化，实际缓存命中以供应商读数为准。

委派指令要求分身通过 `send(target, text)` 只向 `main` 汇报，由主线联系用户。分身仍能调用 `send_message` 和 `ask_user`，直接联系用户的行为不会被拦截。接收方可以通过消息中的会话地址识别来源。主线的 `wait_idle()` 不等待分身。

### 休眠和叫停

- `rest()` 只让发起者休眠，不通知父级，下级继续工作。需要汇报时主动 `send`。
- `rest(target, reason?)` 由父级叫停直属分身及其整棵子树。发起者继续判断。能发消息不代表能叫停对方。
- 叫停关闭旧工作的自动续步，尝试打断前台命令，保留已发生的影响。迟到结果仍记录。新的 `send` 可单独唤醒收件人，询问进度时只汇报，不自动恢复工作。

## 验证

在开发环境运行以下检查。进程用例需要准备外部工具，形式化检查需要 Java。

```sh
python scripts/ci.py python smoke
python scripts/ci.py docs web
python scripts/ci.py process
python scripts/ci.py formal
```

[运行语义规约](docs/架构/运行语义规约.md) · [文档索引](docs/README.md) · [MIT License](LICENSE)
