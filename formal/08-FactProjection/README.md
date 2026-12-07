# 事实重放、缓存与投影版本

## 维护基线

源码同步提交：`a4b5bc07b1a14f80fcfe7a70f977eb1522bce833`。首次维护起点：`0162e65ef8f3b7a89e72eb71964dc3821ce7ffd5`。2026-12-01 按[项目验证技能](../../.claude/skills/verify-konden-formal/SKILL.md)复核 #332，结论为 `in sync`，范围和负对照见下文。模型与配置未改。

2026-11-29 的维护已读 `d746253e`、`f4cb53c4`、`13209aa6`、`7e0093e8`、`d36ff2cf`、`b0a6135d`、`675fe12f`、`0aa7eb3b`、`dc7bdd65`、`5cbfef9f`：外部会话、授权、轨迹、新建与外发状态增加接口，授权事件和绑定删除；未改变追加／Checkpoint 校验、会话缓存版本接纳或记忆当前值所有权。

原始与恢复后的统一 TLC、`$statechart` 均通过，96,506 个去重状态；超过 500 状态的图预算，没有生成完整状态图，没有缩小范围换图。模型无条件接纳旧响应的变异命中 `MonotonicProjection`；隔离 Web 源码删除同一版本判断，现有 GET／mutation 乱序两条回归都捕获版本从 5 倒退到 2。另将隔离 Journal 的 Checkpoint 位置与指纹核对去掉，真实 SQLite 最小复现捕获后到输入被旧状态抹掉。恢复后 12 项持久化／记忆回归、Checkpoint 丢弃重建复现和上述两条 Web 回归通过。原始记录在任务 `.tools/formal-source-sync/08/`。

2026-12-01，#332 将外部执行事实加入同一会话投影，保留 `getConversation.merge` 的版本接纳规则。统一 TLC 与 `$statechart` 正向复核仍为 96,506 个去重状态，五条性质通过。负对照仍在六个状态内命中 `MonotonicProjection`；负对照的后续搜索达到 100,000 状态上限，其余四条性质未检查完毕。

本轮隔离当前 Web 源码，删除 `merge` 的版本判断，现有 `query-last` 回归捕获 revision 从 5 倒退到 2，`mutation-last` 在此变异下通过。恢复原源码后，两项回归及统一模型复跑通过。追加与 Checkpoint 核验未改，本轮未重复其源码变异。ACP 连接、权限与进程回收不在此模型范围，实际证据见[外部执行验收](../../docs/历史/外部执行验收.md)。原始记录留 `.tools/issue332-source-*` 与 `.tools/issue332-statechart-*`。

## 实现与范围

2026-12-07，#345 在 `938a024a` 基线上增加职责文件观察。`ProactiveRecords.observe` 先追加变化事实，模型投影与压缩只重述读取入口，当前正文仍由普通文件拥有，历史观察不反写正文。对应 `Commit`、`Replay` 与 `WriteCurrent` 的边界，未改变模型动作或范围。统一 TLC 与 `$statechart` 正向通过 96,506 个状态和五条性质，超出 500 状态出图预算，未生成完整图。

指定的旧响应接纳变异命中 `MonotonicProjection`，最短路径仍为读取旧版、提交、读取新版、先收到新版、再被旧版覆盖。`$statechart` 负对照的后续搜索达到 100,000 状态上限，其余四条性质未检查完毕。恢复后统一模型复跑通过。隔离源码将变化观察改成仅观察一次，主线与子任务的记录更新回归捕获旧观察未更新；恢复后回归通过。另移除文件版本检查，回归捕获旧摘要覆盖用户纠正。文件版本冲突、正文含义和 Web 草稿不在本模型范围，不能用模型通过代替这些实现证据。原始记录留任务 `.tools/formal-*` 与 `.tools/issue345-source-evidence/`。

`Commit` 以增量归约推进状态，`Replay` 独立查询上次重置之后的增量及最后一次观察。`Capture` 产生有版本的响应，`Deliver` 可按任意顺序接纳。记忆当前值由独立写入动作拥有。对应 [Journal 的追加、快照及 Checkpoint](../../konden/runtime/journal/sqlite.py)、[运行态读取与重放](../../konden/runtime/runtime.py)、[状态归约](../../konden/runtime/state.py)、[Web 会话投影合并](../../web/src/api/kondenApi.ts) 和 [当前记忆存储](../../konden/assistant/memory.py)。

最多三条会话事实、两个可乱序抵达的投影响应、一次缓存丢弃和两次记忆写入。用加一、重置与观察区分顺序，用新值和删除区分当前正文与历史。Journal 长度代表此模型的有序版本；源码还校验 Checkpoint 指纹，Web 使用正式 revision 并接纳同版本响应。模型假定同版本来自同一事实切面，持久格式损坏、版本构造和浏览器渲染留给实现检查。

`Commit` 抽象确定性归约，不逐种枚举产品事件；真实事务只追加事件，`_snapshot_sync` 按 sequence 读取新增前缀。`Rebuild` 对应 `AgentRuntime.state` 以位置、事实指纹和格式／投影版本校验 Checkpoint，未命中时重放事实；丢弃 Checkpoint 或新建 Journal 都不改事实。`Deliver` 对应 `getConversation.merge`；已检查 `putConversation` 的全部 mutation 写入，以及 [eventBridge](../../web/src/realtime/eventBridge.ts)仅做失效通知，现有 RTK Query 回归确认 upsert 同样经过版本判断。正式 revision 来自 [ConversationView](../../konden/assistant/conversations.py)的末条 sequence。

`WriteCurrent` 对应 `MemoryStore.update` 的独立事务；[MemoryContext.observe](../../konden/assistant/context/memory.py)只把当前值作为被动观察追加，不把历史值写回存储。个人和共同记忆都复用该存储，外发消息的本地瞬态状态也不反写权威会话历史。模型不验证所有产品事件的内容、同版本的临时进程显示或任意网络负载；这些源码映射和回归是有限模型之外的实现证据。

## 检查的性质

`ReplayDeterministic` 比对增量与历史查询两个结果。`MonotonicProjection` 将已展示版本与所有已送达响应的最高版本对照，并核对版本对应的内容。`NoReverseRecovery` 检查当前正文仍来自最后一次正式写入，`CacheDiscardable` 检查有无有效缓存时的重建结果。`AppendOnly` 跨相邻状态比较已提交日志的完整前缀。

## 实测与变异复核

在仓库根目录运行 `python scripts/ci.py formal --model 8`。Windows、Temurin 21.0.13.1+2、tla2tools 1.7.4、单个 TLC worker，生成 420,402 个状态，去重后 96,506 个。本轮返回码和耗时见任务原始记录。

在模型临时副本中，将 `Deliver` 中赋给 `projection'` 的版本判断改为直接采用 `response`，保留独立记录的最高送达版本。用同一条命令运行，TLC 报告 `MonotonicProjection`。先捕获版本 0，提交事实后捕获版本 1，先送达 1 再送达 0，共 6 个状态。原模型复核运行通过。

## 日落条件

如果会话不再通过有版本投影向外供给事实，或事实追加、重放与投影接纳已由下层一体验证，删除或缩减对应切面。
