# 事实重放、缓存与投影版本

## 维护基线

源码同步提交：`60fd0ceab1085f4f6d849db0469a910dee5941cd`。2026-12-13 复核为 `updated` + `bug`。从 `a4b5bc07` 核对至本次基线，已读相关提交 `6161751a`、`f7663c3b`、`b26ddb98`、`d3a04178`、`6119cb10`、`a89a1ac2`、`61566d4c`、`6d29f6e2`。

`6161751a` 将子任务的外部执行汇入父会话，`6d29f6e2` 扩展父视图刷新。`revision` 仍取父日志末条 sequence。旧模型通过的 96,506 个状态假定同版本响应数据一致，遗漏了子日志独立变化的路径。

更新后 `python scripts/ci.py formal --model 8` 和 `$statechart` 均报告 `ChildCompletionStable` 失败。首错后图工具复查其余五项触及 100,000 状态上限。用更新后的模型和 `60fd0cea` 的原配置单独复核这五项，373,600 个去重状态全部通过。完整配置保留失败。

### 同版本响应的反例

1. [主会话页面](../../web/src/features/conversation/Conversation.tsx)发起 GET 和选择会话请求。GET 先读到子任务一轮外部执行的 `running`，响应延迟。
2. 子日志写入 `finished`，父日志未追加。选择请求从 [AssistantQueries._subtask_external_tasks](../../konden/assistant/conversations.py) 读到同一轮的 `ended`。
3. 选择响应先经 `putConversation` 写入，随后旧 GET 到达。[getConversation.merge](../../web/src/api/kondenApi.ts) 接纳相同版本，已结束的轮次又显示为运行中，直到再次刷新。实际进程没有重启。

SQLite 复现用 `AssistantQueries.conversation` 取得两份版本 4 的响应。将序列化结果交给隔离的 [Web 乱序用例](../../web/tests/conversationTiming.test.tsx)，控制返回顺序。未修改的缓存代码在 `query-last` 下从 `ended` 退回 `running`，相反顺序通过。未实跑浏览器或真实外部服务。

## 实现与范围

`FinishChild` 对应[外部执行投影](../../konden/assistant/external_execution.py)中同一轮次结束。模型从父已委派、子的一轮外部执行正在运行的切面开始，版本 0 表示该基线。`Response` 合并子状态，`Snapshot` 只保存父状态。`Capture` 取两次读取间没有并发写入的响应，不假设两个 Journal 共享事务。跨读取写入、多子任务、多轮重启与刷新时延未穷尽。

[启动升级](../../konden/assistant/host/subtask_upgrade.py) 在 Host 独占数据根、启动 Worker 前归档原库、改写旧格式并删除旧缓存。`AppendOnly` 检查升级后的在线追加，格式迁移另由[身份与重试回归](../../tests/assistant/test_subtask_upgrade.py)核对。职责文件的当前正文仍归文件所有，[变化观察](../../konden/assistant/proactive_records.py)只向日志追加事实。

`Commit` 以增量归约推进状态，`Replay` 独立查询上次重置之后的增量及最后一次观察。`Capture` 产生有版本的响应，`Deliver` 可按任意顺序接纳。记忆当前值由独立写入动作拥有。对应 [Journal 的追加、快照及 Checkpoint](../../konden/runtime/journal/sqlite.py)、[运行态读取与重放](../../konden/runtime/runtime.py)、[状态归约](../../konden/runtime/state.py)、[Web 会话投影合并](../../web/src/api/kondenApi.ts) 和 [当前记忆存储](../../konden/assistant/memory.py)。

最多三条会话事实、两个可乱序抵达的投影响应、一次缓存丢弃和两次记忆写入。用加一、重置与观察区分顺序，用新值和删除区分当前正文与历史。Journal 长度代表此模型的有序版本；源码还校验 Checkpoint 指纹，Web 使用正式 revision 并接纳同版本响应。同一版本只固定父日志切面，持久格式损坏、版本构造和浏览器渲染留给实现检查。

`Commit` 抽象确定性归约，不逐种枚举产品事件；在线事务只追加事件，`_snapshot_sync` 按 sequence 读取新增前缀。`Rebuild` 对应 `AgentRuntime.state` 以位置、事实指纹和格式／投影版本校验 Checkpoint，未命中时重放事实；丢弃 Checkpoint 或新建 Journal 都不改事实。`Deliver` 对应 `getConversation.merge`；已检查 `putConversation` 的全部 mutation 写入，以及 [eventBridge](../../web/src/realtime/eventBridge.ts)仅做失效通知，现有 RTK Query 回归确认 upsert 同样经过版本判断。正式 revision 来自 [ConversationView](../../konden/assistant/conversations.py)的末条 sequence。

`WriteCurrent` 对应 `MemoryStore.update` 的独立事务；[MemoryContext.observe](../../konden/assistant/context/memory.py)只把当前值作为被动观察追加，不把历史值写回存储。个人和共同记忆都复用该存储，外发消息的本地瞬态状态也不反写权威会话历史。模型不验证所有产品事件的内容、同版本的临时进程显示或任意网络负载；这些源码映射和回归是有限模型之外的实现证据。

## 检查的性质

`ReplayDeterministic` 比对增量与历史查询两个结果。`MonotonicProjection` 将已展示版本与所有已送达响应的最高版本对照，并核对版本对应的内容。`NoReverseRecovery` 检查当前正文仍来自最后一次正式写入，`CacheDiscardable` 检查有无有效缓存时的重建结果。`AppendOnly` 跨相邻状态比较已提交日志的完整前缀。

`ChildCompletionStable` 检查同一父版本下，已送达的本轮结束状态不能被旧响应覆盖。新增这一检查，原有五条性质、范围与死锁设置均保留。

## 实测与变异复核

在独立副本把 `Deliver` 的版本判断改成直接接纳 `response`，`MonotonicProjection` 在五步内失败。隔离 Web 源码移除版本判断，已有 `query-last` 回归捕获版本从 5 退至 2。还原后两个异版本用例均通过，同版本缺陷仍在。另在 SQLite 移除 Checkpoint 位置和指纹核验，旧缓存遮蔽新输入，还原后重放和丢弃缓存重建均通过。

## 日落条件

如果会话不再通过有版本投影向外供给事实，或事实追加、重放与投影接纳已由下层一体验证，删除或缩减对应切面。
