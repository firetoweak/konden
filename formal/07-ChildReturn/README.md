# 父子委派、回传与回收

## 维护基线

源码同步提交：`34981acdeb69db2483ffb0f332ef114f318b7813`。首次维护起点：`7d03e3aeaa92e51d3c7500582ec78bea15e8965e`。2026-11-29 按[项目验证技能](../../.agents/skills/verify-konden-formal/SKILL.md)复核，结论为 `in sync`。已读覆盖增量 `2f897d13`、`d746253e`、`0aa7eb3b`、`ac0aee08`、`dcd8ebe0`、`dc7bdd65`、`3fae2f87`、`5cbfef9f`：附件取消收口、外部 A2A、Bot 模型选择、供应商会话身份、澄清、授权删除、终端活动缓存删除及控制恢复，未改变本条父子事实协议。模型与配置未改。

原始与恢复后的统一 TLC、`$statechart` 均通过，127 个去重状态，图合并为 8 个状态、22 条箭头，省略同标签内的 192 步。两项指定模型变异分别命中 `AtMostOnceAccept`、`InterruptionStaysUnknown`；重复接纳变异使记录无界，图工具对其他五条规则触及首错后 100,000 状态限制，未算通过。隔离源码令普通回复每次重建投递身份，真实 Host／Worker 恢复回归看到父收到两条相同进度。恢复后 14 项协议与中断测试、3 个子测试及同一真实进程回归均通过。原始记录在任务 `.tools/formal-source-sync/07/`。

## 实现与范围

`Delegate` 表示父 Step 已提交带稳定身份的委派命令，`CreateChild` 和 `Start` 分别建立子任务和启动执行。子回复命令或结束事实先留在子时间线，`Deliver` 与父的 `Accept` 可以隔着父进程故障。普通回复和结束通知使用不同投递身份。对应 [委派投影、回传身份与 rehydrate](../../konden/assistant/subagent/subagent.py)、[Host 的进程与消息路由](../../konden/assistant/host/supervisor.py) 和 [Worker 的中断恢复](../../konden/assistant/host/worker.py)。

一个父、一个子、一次普通回复，最多一次父崩溃或子操作中断。父的待协作关系从已提交委派和结束事实恢复，子可以空闲；显式回收和中断通知都经过子的结束事实。实际中断通知使用 `failure` 字段说明存在结果未取得的操作，模型用 `unknown` 保留这个含义。多轮指令、已识别的业务失败、工作区内容与父的成果验收均在边界之外。

`Delegate` 的 child 身份由父会话和已提交 command 派生；Host `create_child` 在每子锁内通过 [SessionStore.create](../../konden/assistant/host/session_store.py) 建立 Journal 和 task，确认的是持久创建，执行初始化可晚到。`WriteReply` 是子已提交的普通投递命令，`WriteClosure` 是 `persist_return` 的单一 return；`reply_arguments`、`closed_arguments` 分开命名普通回复与结束投递，由 [Journal.accept_delivery](../../konden/runtime/journal/sqlite.py)按身份幂等接纳。`Recover` 对应 `project_pending` 与 `rehydrate`，从父自己的委派减已失败／已结束关系；空闲不构成回收依据。Host `_reclaim_child` 等旧 Worker 离场后才落子的 return 并通知父，Worker 接管先恢复原普通消息，再把遗留操作的未知交回父，不重启已 return 的子。外部 Codex A2A 使用独立协议，未纳入此模型。

## 检查的性质

`AtMostOnceAccept` 核对父按回传身份接纳一次。`DispatchIsNotCompletion` 检查回传前父只看到委派；`InterruptionStaysUnknown` 禁止中断后再启动或报告确定结果。`RecoveryFromOwnDelegations` 和 `ReclaimIsExplicit` 检查恢复依据及显式回收原因。`EventuallyReported` 以传输可推进、子最终愿意回复或已走到回收或中断为前提。健康但持续沉默的子可以一直等候。

## 实测与变异复核

在仓库根目录运行 `python scripts/ci.py formal --model 7`。Windows、Temurin 21.0.13.1+2、tla2tools 1.7.4、单个 TLC worker，生成 332 个状态，去重后 127 个。本轮返回码和耗时见任务原始记录。

在模型临时副本中，删除 `Accept` 中的 `r.id \notin AcceptedIds` 条件，使同一投递可以再写一次。用同一条命令运行，TLC 报告 `AtMostOnceAccept`。子写下普通回复并投递，父连续接纳同一身份两次，共 8 个状态。原模型复核运行通过。

将 `WriteClosure` 的中断值换成 `failed`，沿原路径复核，TLC 在第 6 个状态报 `InterruptionStaysUnknown`。

## 日落条件

如果父子协作协议移除，或委派、回传去重和显式结束全部下沉到已经验证的统一协议，删除本模型。
