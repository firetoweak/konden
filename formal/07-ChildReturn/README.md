# 父子委派、回传与回收

## 维护基线

源码同步提交：`34981acdeb69db2483ffb0f332ef114f318b7813`。首次维护起点：`7d03e3aeaa92e51d3c7500582ec78bea15e8965e`。2026-11-29 按[项目验证技能](../../.claude/skills/verify-konden-formal/SKILL.md)复核，结论为 `in sync`。已读覆盖增量 `2f897d13`、`d746253e`、`0aa7eb3b`、`ac0aee08`、`dcd8ebe0`、`dc7bdd65`、`3fae2f87`、`5cbfef9f`：附件取消收口、外部 A2A、Bot 模型选择、供应商会话身份、澄清、授权删除、终端活动缓存删除及控制恢复，未改变本条父子事实协议。模型与配置未改。

原始与恢复后的统一 TLC、`$statechart` 均通过，127 个去重状态，图合并为 8 个状态、22 条箭头，省略同标签内的 192 步。两项指定模型变异分别命中 `AtMostOnceAccept`、`InterruptionStaysUnknown`；重复接纳变异使记录无界，图工具对其他五条规则触及首错后 100,000 状态限制，未算通过。隔离源码令普通回复每次重建投递身份，真实 Host／Worker 恢复回归看到父收到两条相同进度。恢复后 14 项协议与中断测试、3 个子测试及同一真实进程回归均通过。原始记录在任务 `.tools/formal-source-sync/07/`。

## 本轮 PoC 增量与复核（2026-12-02）

本轮源码同步提交：`d59ab05889a1f75cc61d2bf1aec261a9bfa373d8`，结论为 `updated`。该提交包含以下扩展及真实应用复验后的 Git 入口修正。

原五条安全性质与 `EventuallyReported` 保留。`RequestFinish` / `RequestReclaim` 对应子任务与主线的明确结束请求；`closeIntent` 在父崩溃中保留，对应子 Journal 的持久结束请求。`StopExecution` 抽象本线命令、Worker 连接和外部轮次全部停止；`ReleaseWorktree` 仅在成果已落地时解除；`BlockFinish` 保留工作树并重新允许处理，`RepairWork` 后可重试。阻塞通知仅到子工作线，不虚构父已收到普通回复。

有限范围增加一个资源组和一棵工作树，最多一次阻塞；第二次请求需先处理脏树。`SuccessfulCloseReleasesResources` 只约束成功回收，未知中断仍保留原 `unknown` 语义，其资源清理不在该性质内。`CloseIntentIsDurable` 检查明确结束依据不随崩溃丢失；`BlockedWorkIsPreserved` 检查阻塞期间不删除成果。多棵树、真实 Git/ACP 终止、人的暂停、材料权限和消息路由仍靠对应进程/契约回归，不由这个有限模型证明。

本轮统一入口 `python scripts/ci.py formal --model 7` 与 `$statechart` 均通过全部九项性质：生成 2,054 个状态、去重 746 个。使用 Temurin 21.0.13.1+2 与固定的 tla2tools 1.7.4；状态数超过 500 的出图预算，没有缩小模型换图。

五项模型负对照均由统一入口及 `$statechart` 捕获：重复接纳 7 步、把未知改成失败 5 步、成功关闭遗漏资源条件 5 步、崩溃丢失关闭意图 5 步、阻塞时解除工作树 6 步。重复接纳变异的其他性质搜索触及 100,000 状态限制，报告中的未检查项不算通过。隔离源码分别省略外部停止、丢弃未落地成果、跳过恢复收尾、重建回传身份，生命周期回归分别因未停止、成果丢失、未交回、重复结果而失败；恢复后通过。并发结束与人的停止共用一次收尾由独立进程回归保护。

源码对应为子 Journal 的结束请求与阻塞事实、Host 的单次收尾任务、已有 Git 工作树保留检查以及稳定回传身份。原始日志、变异与最短反例位于本任务 `.tools/verification/subtask-handoff/`。后文 127 状态和旧源码提交仅是历史基线，不代表此次扩展的状态数；实际 Git/ACP 行为另见 [#340 的应用验证](https://github.com/firetoweak/konden/pull/340)。

## 实现与范围

切换到子任务入口后，恢复仍沿用原命令、工作线和投递身份。现有模型的九项性质和五个模型负对照均已复核。另在真实 SQLite 记录上核对了交接范围和重复投递，故意保留旧的投递指纹会使迁移回归失败。模型本身不检查磁盘格式转换。

`Delegate` 表示父 Step 已提交带稳定身份的委派命令，`CreateChild` 和 `Start` 分别建立子任务和启动执行。子回复命令或结束事实先留在子时间线，`Deliver` 与父的 `Accept` 可以隔着父进程故障。普通回复和结束通知使用不同投递身份。对应 [委派投影、回传身份与 rehydrate](../../konden/assistant/subtasks.py)、[Host 的进程与消息路由](../../konden/assistant/host/supervisor.py) 和 [Worker 的中断恢复](../../konden/assistant/host/worker.py)。

一个父、一个子、一次普通回复，最多一次父崩溃或子操作中断。父的待协作关系从已提交委派和结束事实恢复，子可以空闲；显式回收和中断通知都经过子的结束事实。实际中断通知使用 `failure` 字段说明存在结果未取得的操作，模型用 `unknown` 保留这个含义。多轮指令、已识别的业务失败、工作区内容与父的成果验收均在边界之外。

`Delegate` 的 child 身份由父会话和已提交 command 派生；Host `create_child` 在每子锁内通过 [SessionStore.create](../../konden/assistant/host/session_store.py) 建立 Journal 和 task，确认的是持久创建，执行初始化可晚到。`WriteReply` 是子已提交的 `send_message(recipient="main")` 命令，`WriteClosure` 是 `persist_return` 的单一 return；`reply_arguments`、`closed_arguments` 分开命名普通回复与结束投递，由 [Journal.accept_delivery](../../konden/runtime/journal/sqlite.py)按身份幂等接纳。`Recover` 对应 `project_pending` 与 `rehydrate`，从父自己的委派减已失败／已结束关系；空闲不构成回收依据。Host `_reclaim_child` 等旧 Worker 离场后才落子的 return 并通知父，Worker 接管先按原命令身份恢复子任务显式消息，再把遗留操作的未知交回父，不重启已 return 的子。发给 `user` 的窗口回复只写子 Journal，不产生父回传；该路由、显式 `rest` 续步和窗口去重由实现回归验证，不在此模型的九项性质内。外部执行使用独立的任务协议，未纳入此模型。

## 显式消息增量复核（2026-12-11）

本次实现把普通正文投递替换为 `send_message(recipient="main")`，保留原回传身份和接纳协议；模型与配置未变。统一 TLC 与 `$statechart` 均通过九项性质，生成 2,054 个状态、去重 746 个，超过出图预算，未缩小范围换图。

本次涉及的两项指定负对照分别命中 `AtMostOnceAccept`（7 步）与 `InterruptionStaysUnknown`（5 步）。重复接纳变异无界，图工具对余下性质触及 100,000 状态限制，未算通过。隔离源码改为每次生成回传身份后，丢回执恢复用例检测到父收到两条消息；还原源码和模型后复跑通过。真实 Worker 的窗口消息与主线消息分别核对了提交后丢回执恢复，窗口与主线各只保留一条逻辑消息。用户窗口路由、纯正文拦截及发送后续步仍属于实现回归与 Web 验收范围，不由本模型证明。

## 检查的性质

`AtMostOnceAccept` 核对父按回传身份接纳一次。`DispatchIsNotCompletion` 检查回传前父只看到委派；`InterruptionStaysUnknown` 禁止中断后再启动或报告确定结果。`RecoveryFromOwnDelegations` 和 `ReclaimIsExplicit` 检查恢复依据及显式回收原因。`EventuallyReported` 以传输可推进、子最终愿意回复或已走到回收或中断为前提。健康但持续沉默的子可以一直等候。

## 历史实测与变异复核（扩展前）

在仓库根目录运行 `python scripts/ci.py formal --model 7`。Windows、Temurin 21.0.13.1+2、tla2tools 1.7.4、单个 TLC worker，生成 332 个状态，去重后 127 个。本轮返回码和耗时见任务原始记录。

在模型临时副本中，删除 `Accept` 中的 `r.id \notin AcceptedIds` 条件，使同一投递可以再写一次。用同一条命令运行，TLC 报告 `AtMostOnceAccept`。子写下普通回复并投递，父连续接纳同一身份两次，共 8 个状态。原模型复核运行通过。

将 `WriteClosure` 的中断值换成 `failed`，沿原路径复核，TLC 在第 6 个状态报 `InterruptionStaysUnknown`。

## 日落条件

如果父子协作协议移除，或委派、回传去重和显式结束全部下沉到已经验证的统一协议，删除本模型。
