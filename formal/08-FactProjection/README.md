# 事实重放、投影缓存与翻页

源码同步提交：`34646fa011d3c151d2edd7c14b3328643e63e125`，`updated`。从 `ee8631f4` 核到 #475，创建话题后会取消旧轮询并重新读取。旧模型检查了 336,876 个状态，全部通过，但它只允许上一轮响应处理完成后再轮询，遗漏了取消后旧响应迟到的交错。

## 范围与对应

- [Journal](../../konden/runtime/journal/sqlite.py) 在线追加事实。[StateProjector](../../konden/runtime/state.py) 和[对话投影](../../konden/assistant/attention.py) 可以沿已匹配的前缀增量归约。`SavePrefix` 保存内存前缀，`Rebuild` 归约后缀，`Discard` 丢弃缓存。`Replay` 从完整历史独立计算结果，`ReplayDeterministic`、`CacheDiscardable`、`AppendOnly` 检查二者一致和只追加。已移除的 SQLite Checkpoint 不再参与恢复。
- `WriteCurrent` 改变[当前认知正文](../../konden/assistant/memory.py)，`Commit` 只记下观察。`NoReverseRecovery` 禁止历史观察反写当前值。对 SOUL 与 MEMORY 分别应用这条单篇性质，不假设两篇同时更新；不同角色观察哪些正文由源码回归验证。
- [MainSession.conversation](../../konden/assistant/main.py) 提供同一会话空间的版本。[useConversation](../../web/src/features/conversation/useConversation.ts) 同一时刻只允许一个有效轮询，翻页独立进行。`Capture` 取得版本，`Deliver` 允许响应乱序。`MonotonicProjection` 要求游标等于已接纳的最新轮询版本。`NoStalePage` 检查翻页返回时比游标旧的页不能进入窗口，重新读取另算一次请求。
- [发送](../../web/src/App.tsx)成功且从空白或选中消息新建话题，或 `replyTo === null` 时，`refreshTail` 取消旧轮询并发起新读取。`AbortPoll` 使在途轮询失效，下一次 `Capture(TRUE)` 取新版本。两步之间允许追加事实，因为发起请求时还不知道服务端会读到哪个版本。`Deliver` 对应解析后通过 `signal.aborted` 检查并更新投影。已取消的响应返回时状态不变，`AbortedPollIgnored` 要求它永远不进入已接纳集合，即使版本相同。

最多三条事实、两次读取、两次正文更新和一次缓存丢弃。取消时机任意，不验证发送触发条件、断线重试或最终刷新。不假设公平性。加一、重置、观察代表有序归约，未穷尽业务事件、异常数据、跨空间切换、多个窗口间的显示顺序或渲染。

## 复核

`python scripts/ci.py formal --model 8` 与 `$statechart` 检查通过，501,264 个不同状态，七项性质全部通过。正例超过 500 状态绘图上限。

取消页版本比较命中 `NoStalePage`，最短路径为读旧页、追加事实、读新轮询、轮询先到、旧页后到。让翻页也写游标命中 `MonotonicProjection`。

在 `Deliver` 去掉 `i \notin aborted` 后，读取、取消、接纳旧轮询三步即违反 `AbortedPollIgnored`。另一路径为读版本 0、追加事实、取消、读版本 1、接纳版本 1、接纳版本 0，六步违反 `MonotonicProjection`。三个变异版的后续检查都达到 100,000 状态上限。前两个各有六项未查完，取消变异有五项未查完。

[创建话题回归](../../web/tests/attention.test.tsx)检查取消和草稿保留。本轮单删响应后的取消判断时，这组用例仍通过。复核时在隔离副本中用[分页测试](../../web/tests/paging.test.tsx)的 `renderHook` 挂载 `useConversation`，令首次请求保持在途，模拟忽略取消的传输。调用 `refreshTail()`，先返回同空间版本 2，等刷新结束后再放行版本 1，后续轮询保持未决。分别删除 `poll.abort()` 或解析后的 `if (signal.aborted) return`，两次都观察到版本从 2 退至 1。还原后保持版本 2。

隔离源码跳过首条增量，[分页接口回归](../../tests/channels/test_conversation_pages.py) 发现缺失新消息。删除前端旧页重读判断，[翻页竞争回归](../../web/tests/paging.test.tsx) 读到旧内容。两处还原后通过。

隔离源码只记录首次观察时，[记忆投影回归](../../tests/assistant/test_personal_memory.py) 捕获更新后仍读到第 0 版，恢复后通过。模型不验证迁移内容、会话写权限或模型的语义判断。

前缀复用、轮询取消或独立分页被替换时移除相应动作和性质。若同层已有覆盖上述交错的验证，删除本模型。
