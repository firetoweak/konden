# 群聊投递、回应消费与接管

## 维护基线

源码同步提交：`d64d2849bb1827d39103562ec2339b8f35effb5c`。首次维护起点：`7d03e3aeaa92e51d3c7500582ec78bea15e8965e`。2026-11-29 按[项目验证技能](../../.claude/skills/verify-konden-formal/SKILL.md)复核，结论为 **`updated`**。修复 [#322](https://github.com/firetoweak/konden/issues/322) 后，模型保留缓存准入和传输失败窗口，新增失效与重建步骤，全部原性质通过；配置、额度、崩溃次数及公平性假设均未削弱。

此前在 `34981acdeb69db2483ffb0f332ef114f318b7813` 复现默认额度 20 仍接纳 21 条，源于 `ccc2dd12cc3f2e5935900f7e91714785274d67cc` 引入内存索引后，成员投递失败没有使源头缓存失效。旧模型直接用权威日志计数准入，遗漏该窗口；按源码拆分后，原 `BudgetNeverExceeded` 给出 17 步反例。区间内 `dc7bdd65` 只改同事状态呈现，不是该缺陷的引入点。原审计与复现保留在任务 `.tools/formal-source-sync/06/`。

## 实现与范围

本轮源码同步提交：`d59ab05889a1f75cc61d2bf1aec261a9bfa373d8`。

2026-12-02 子任务 PoC 复核：发送者沿实际工作线保留操作身份，群成员仍按 Bot 识别；群事实、回应消费、额度及恢复协议未改，模型结论为 `in sync`。统一入口与 `$statechart` 再次通过全部五项性质，仍为 106,194 个去重状态。缓存不失效、重复发送、从成员副本恢复三项负对照分别在 17、10、3 步触发对应性质；负对照中未检查项保留原报告。隔离源码移除失败后的缓存失效，真实 Host/SQLite 回归错误接纳超额消息；恢复后通过。记录在 `.tools/verification/subtask-handoff/`，不据此声称真实 GitHub 事件链路已经跑通。

`Send` 对应 [AgentGroups.send](../../konden/assistant/host/agent_groups.py) 的 `group.drive` 落账，原子接纳 outbox 发言、消费的回应关系、讨论深度和下一批收件人；成员副本和回应请求可晚到。`CompleteSend` 对应 [AgentMessages.send_group](../../konden/assistant/host/agent_messages.py) 正常返回后按稳定身份记入源头索引。`DeliveryFailure` 对应成员投递异常：已接纳事实不回滚，缓存失效且原始异常继续上抛。

`recorded` 是缓存计数，`usageValid` 是其有效性；失败时保留旧缓存内容但禁止再用它准入。`FlushPending` 补送旧 outbox；`ReindexUsage` 在补送后从权威记录重建索引，再允许新发言。这个顺序对应发送串行锁、群锁，以及下一次准入读取 `OriginUsage` 的实际调用顺序。缓存不是第二事实源，沿原身份重试不会重复计数。

模型 `log` 包括已接纳而未完成成员投递的 outbox，`copies` 表示成员已落账，不保证发送者收到确认。`needsFlush` 保留未完成的确认，`sending` 期间不进入同群插话或派单写入。Host 丢失队列后，`Recover` 从群端发言与派单记录恢复；源码 `prepare_recovery` 先发布已接纳 outbox，再重建源头索引。`issued` 是已持久登记的派单，`queue` 是尚未开始派单的集合，不逐字等同源码的 pending/batch/active 容器；确认丢失仍按稳定 attention 身份重投。人的新发言替换尚待推进的安排，不撤回已经收到的请求。

范围保持为两个成员、一个活动讨论、一条人的替换插话、Host 或成员合计最多两次崩溃。三个候选发送身份竞争同一源头的两个名额，轮数上限二，回复上限一或二。每条发言只有一个下一回应者，正文用身份标记，重试必须匹配原正文。这里验证安全性，不要求成员一定回应，没有公平性假设；多成员批次合并、跨群源头竞争和全部 IPC 时序不在本有限模型中。

## 检查的性质

`AtMostOnceConsume` 核对回应关系只消费一次；`IdempotentSend` 要求同一身份只有一条发言；`BudgetNeverExceeded` 约束轮数、回复量与源头量；`RecoveryFromGroupLog` 对照权威安排与重建队列；`InterjectionDoesNotRevoke` 保证已经收到的消息和回应请求不被撤回。全部保持原定义。

## 实测与变异复核

统一命令 `python scripts/ci.py formal --model 6` 通过：1,038,672 个生成状态、106,194 个去重状态。`$statechart` 确认全部五项性质，状态数超过 500 的出图预算，故不生成正向全图；没有缩小范围换图。

在独立副本让 `DeliveryFailure` 错误保留缓存有效性，`BudgetNeverExceeded` 在 17 步后失败。指定变异删除新发送的身份去重，`IdempotentSend` 在 10 步后失败，并可进一步破坏恢复队列；另一变异从成员副本推断恢复队列，`RecoveryFromGroupLog` 在 2 步后失败。每项均运行相同统一入口，并取得 `$statechart` 反例路径。群模型首错后逐性质搜索可能触及工具的 100,000 状态限制，这些负对照报告里的 `Rules not checked` 如实保留，不表示其他性质通过；恢复原模型后的正向运行完整通过。

[实现回归](../../tests/assistant/test_agent_groups.py) 使用真实 Runtime 命令身份、Host 路由与 SQLite，只替代成员传输：覆盖提交前投递失败、接收方提交后确认丢失，新发送受限，原身份重试不多占，缓存重建前后计数一致。隔离源码移除异常后的缓存失效，这个回归再次接纳超额消息并失败；恢复后通过。另按产品默认额度 20 实跑两种失败窗口，均只接纳 20 条，第 21 个身份返回 `ORIGIN_LIMIT_REACHED`，缓存与 Journal 重建均计 20。

原始日志、补丁、默认额度复现与图在任务 `.tools/fix322-323/06/`。未用这些受控传输回归声称浏览器、真实供应商、多群共同竞争或跨平台进程通过。

## 日落条件

如果群不再维护回应关系和额度，或权威群事务及成员投递已由同一个更低层协议模型覆盖，删除本模型。
