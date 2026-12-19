# 事实重放、缓存与投影版本

> 指向旧版本的链接仅供追溯。旧 Host、团队通信和 Web 应用已移除，相关验证结果只适用于旧版本。

## 维护基线

源码同步提交：`cee07089341e98d19d60123f1dddc47acf1344a7`。2026-12-13 复核为 `updated`。从 `a4b5bc07` 起核对了 `6161751a`、`f7663c3b`、`b26ddb98`、`d3a04178`、`6119cb10`、`a89a1ac2`、`61566d4c`、`6d29f6e2`，在 `fa66b32d` 捕获产品反例，随后核对了本次修复。

`6161751a` 将子任务的外部执行汇入父会话，`6d29f6e2` 扩展父视图刷新。旧模型假定同版本响应数据一致，遗漏子日志独立更新。原实现中，GET 先读取运行中的轮次，子日志随后记录结束，选择会话的响应先显示结束。旧 GET 最后到达，父版本相同，页面又显示运行中。SQLite 和 Web 缓存复现了这个五步反例。

## 实现与范围

`FinishChild` 对应[子会话的外部执行](../../konden/assistant/external_execution.py)结束本轮，并推进子日志版本。`Snapshot` 只包含父状态。`Response` 另带子状态及其版本。[父会话查询](https://github.com/firetoweak/konden/blob/23338c848f0673c6abb456223153bb7fe2500731/konden/assistant/conversations.py)从同一份子日志快照投影该会话的全部外部任务并取末条 sequence。父日志不为子进度追加事件。

[Web 契约](https://github.com/firetoweak/konden/blob/23338c848f0673c6abb456223153bb7fe2500731/web/src/api/externalContracts.ts)要求汇入的子任务同时携带所属会话身份和版本。`Deliver` 对应 [mergeConversation](https://github.com/firetoweak/konden/blob/23338c848f0673c6abb456223153bb7fe2500731/web/src/api/kondenApi.ts)，父内容和各子会话的整组外部任务分别按各自版本接纳。没有子任务数据的旧响应不能抹掉已有任务。任务由所属日志累积，结束后仍保留；新一轮可随更新的子日志显示为运行中。

模型从父已委派、子的一轮外部执行正在运行的切面开始，父子版本 0 分别代表各自基线。只建模一个子会话的一次结束。`Capture` 覆盖两次读取之间没有并发写入的情况，不假设两个 Journal 共享事务。跨读取写入、多子任务、多轮次及刷新时延未穷尽。

[启动升级](https://github.com/firetoweak/konden/blob/23338c848f0673c6abb456223153bb7fe2500731/konden/assistant/host/subtask_upgrade.py) 在 Host 独占数据根、启动 Worker 前归档原库、改写旧格式并删除旧缓存。`AppendOnly` 检查升级后的在线追加，格式迁移另由[身份与重试回归](https://github.com/firetoweak/konden/blob/23338c848f0673c6abb456223153bb7fe2500731/tests/assistant/test_subtask_upgrade.py)核对。[认知观察](../../konden/assistant/context/memory.py)只向日志追加事实，当前 Markdown 正文由 SQLite 持有。

`Commit` 以增量归约推进状态，`Replay` 独立查询上次重置之后的增量及最后一次观察。`Capture` 产生有版本的响应，`Deliver` 可按任意顺序接纳。记忆当前值由独立写入动作拥有。对应 [Journal 的追加、快照及 Checkpoint](../../konden/runtime/journal/sqlite.py)、[运行态读取与重放](../../konden/runtime/runtime.py)、[状态归约](../../konden/runtime/state.py)、[Web 会话投影合并](https://github.com/firetoweak/konden/blob/23338c848f0673c6abb456223153bb7fe2500731/web/src/api/kondenApi.ts) 和 [当前记忆存储](../../konden/assistant/memory.py)。

最多三条会话事实、两个可乱序抵达的投影响应、一次缓存丢弃和两次记忆写入。用加一、重置与观察区分顺序，用新值和删除区分当前正文与历史。Journal 长度代表此模型的有序版本；源码还校验 Checkpoint 指纹，Web 使用正式 revision 并接纳同版本响应。同一版本只固定父日志切面，持久格式损坏、版本构造和浏览器渲染留给实现检查。

`Commit` 抽象确定性归约，不逐种枚举产品事件；在线事务只追加事件，`_snapshot_sync` 按 sequence 读取新增前缀。`Rebuild` 对应 `AgentRuntime.state` 以位置、事实指纹和格式／投影版本校验 Checkpoint，未命中时重放事实；丢弃 Checkpoint 或新建 Journal 都不改事实。`Deliver` 对应 `getConversation.merge`；已检查 `putConversation` 的全部 mutation 写入，以及 [eventBridge](https://github.com/firetoweak/konden/blob/23338c848f0673c6abb456223153bb7fe2500731/web/src/realtime/eventBridge.ts)仅做失效通知，现有 RTK Query 回归确认 upsert 同样经过版本判断。正式 revision 来自 [ConversationView](https://github.com/firetoweak/konden/blob/23338c848f0673c6abb456223153bb7fe2500731/konden/assistant/conversations.py)的末条 sequence。

`WriteCurrent` 对应 `MemoryStore.update` 的独立事务；[MemoryContext.observe](../../konden/assistant/context/memory.py)只把当前值作为被动观察追加，不把历史值写回存储。个人和共同记忆都复用该存储，外发消息的本地瞬态状态也不反写权威会话历史。模型不验证所有产品事件的内容、同版本的临时进程显示或任意网络负载；这些源码映射和回归是有限模型之外的实现证据。

## 检查的性质

`ReplayDeterministic` 比对增量与历史查询两个结果。`MonotonicProjection` 将已展示版本与所有已送达响应的最高版本对照，并核对版本对应的内容。`NoReverseRecovery` 检查当前正文仍来自最后一次正式写入，`CacheDiscardable` 检查有无有效缓存时的重建结果。`AppendOnly` 跨相邻状态比较已提交日志的完整前缀。

`ChildCompletionStable` 要求已送达的子任务本轮结束状态不能被旧响应覆盖。修复前仅在父版本相同的情况下检查。父子版本独立合并后，去掉相同父版本的前提，对所有响应顺序检查。其余五项性质、原有界限和死锁设置均保留。

## 实测与变异复核

`python scripts/ci.py formal --model 8` 与 `$statechart` 在修复后及撤销变异后均通过，365,500 个去重状态，六条性质均已检查。超过 500 状态的正向出图预算。

在独立副本分别把 `Deliver` 的 `parent` 改为直接接纳 `response`，把 `owner` 改为沿用 `parent.child`。前者让旧响应覆盖新版父投影，触发 `MonotonicProjection`。后者重现本次缺陷，触发 `ChildCompletionStable`。最短反例均为五步。两次变异首错后，图工具复查另五项都触及 100,000 状态上限，未计通过。

[SQLite 回归](https://github.com/firetoweak/konden/blob/23338c848f0673c6abb456223153bb7fe2500731/tests/assistant/test_subtask_observation.py)核对父版本不变、子版本推进。隔离源码改用子日志首条位置时回归失败。[Web 乱序回归](https://github.com/firetoweak/konden/blob/23338c848f0673c6abb456223153bb7fe2500731/web/tests/conversationTiming.test.tsx)覆盖父版本相同、较低和较高，两个子任务分别结束和进入下一轮。恢复旧合并逻辑后三种情况均失败。还原修复后全部通过。

Windows Chrome 在生产构建中重放 SQLite 生成的两份父版本 4 响应，子版本 4 的运行中响应晚于版本 5 的结束响应到达，页面仍显示等待中。名册、摘要和网络顺序受控，未实跑真实模型外派。证据留在任务 `.tools/fix/`。

## 日落条件

如果会话不再通过有版本投影向外供给事实，或事实追加、重放与投影接纳已由下层一体验证，删除或缩减对应切面。
