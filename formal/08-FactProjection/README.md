# 事实重放、投影缓存与翻页

源码同步提交：`7792d1e21fb971be32fc720af38ed3b09c2dd463`，`in sync`。从 `64cdb073` 核对至本次单篇记忆改动。记忆存储持有当前正文与版本，[上下文](../../konden/assistant/context/memory.py)只在观察到变化时追加事实。历史投影使用当时已提交的正文。轮询与翻页的版本判据未变。

## 范围与对应

- [Journal](../../konden/runtime/journal/sqlite.py) 在线追加事实。[StateProjector](../../konden/runtime/state.py) 和[对话投影](../../konden/assistant/attention.py) 可以沿已匹配的前缀增量归约。`SavePrefix` 保存内存前缀，`Rebuild` 归约后缀，`Discard` 丢弃缓存。`Replay` 从完整历史独立计算结果，`ReplayDeterministic`、`CacheDiscardable`、`AppendOnly` 检查二者一致和只追加。已移除的 SQLite Checkpoint 不再参与恢复。
- `WriteCurrent` 改变[当前认知正文](../../konden/assistant/memory.py)，`Commit` 只记下观察。`NoReverseRecovery` 禁止历史观察反写当前值。对 SOUL 与 MEMORY 分别应用这条单篇性质，不假设两篇同时更新；不同角色观察哪些正文由源码回归验证。
- [MainSession.conversation](../../konden/assistant/main.py) 提供同一会话空间的版本。[useConversation](../../web/src/features/conversation/useConversation.ts) 串行轮询，独立翻页。`Capture` 取得版本，`Deliver` 允许响应乱序。`MonotonicProjection` 要求游标等于已收到的最新轮询版本。`NoStalePage` 检查翻页返回时比游标旧的页不能进入窗口，重新读取另算一次请求。

最多三条事实、两次读取、两次正文更新和一次缓存丢弃。不假设公平性。加一、重置、观察代表有序归约，未穷尽业务事件、异常数据、跨空间切换、多个窗口间的显示顺序或渲染。

## 复核

`python scripts/ci.py formal --model 8` 与 `$statechart` 检查通过，336,876 个不同状态。正例超过 500 状态绘图上限。

取消页版本比较命中 `NoStalePage`，最短路径为读旧页、追加事实、读新轮询、轮询先到、旧页后到。让翻页也写游标命中 `MonotonicProjection`。两次负对照的首错后复查都达到 100,000 状态上限，其余五条性质不计为变异版通过。

隔离源码跳过首条增量，[分页接口回归](../../tests/channels/test_conversation_pages.py) 发现缺失新消息。删除前端旧页重读判断，[翻页竞争回归](../../web/tests/paging.test.tsx) 读到旧内容。两处还原后通过。

隔离源码只记录首次观察时，[记忆投影回归](../../tests/assistant/test_personal_memory.py) 捕获更新后仍读到第 0 版，恢复后通过。模型不验证迁移内容、会话写权限或模型的语义判断。

前缀复用或独立分页被替换时移除相应动作和性质。若同层已有覆盖上述交错的验证，删除本模型。
