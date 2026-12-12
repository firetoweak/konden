# 父子委派、回传与回收

## 维护基线

源码同步提交：`60fd0ceab1085f4f6d849db0469a910dee5941cd`。2026-12-13 复核为 `in sync`。从 `555caaeb` 核对至本次基线，已读相关提交 `6d29f6e2`、`60306c9a`、`c0e416ca`、`60fd0cea`。

外部执行计入子任务的活跃状态，旧工作树阻塞分支移除。`project_pending` 仍由父自己的委派推导。`_reclaim_child` 仍在停止会话命令、等待 Worker 离场、停止外部轮次之后才调用 `persist_return`。休息补交未改变不确定外部操作的未知语义。

统一 TLC 和 `$statechart` 通过，285 个去重状态。下表四种模型负对照均命中指定性质。隔离源码跳过外部停止，真实 ACP 夹具在回传后写出 `late-write`。还原后同一回归通过。

## 当前契约与源码对应

`Delegate` 表示父 Step 已提交带稳定身份的委派命令。`CreateChild` 与 `Start` 对应 [SessionStore.create](../../konden/assistant/host/session_store.py) 和 Worker 启动。委派确认持久创建，不确认语义完成。

`WriteReply` 对应子任务显式 `send_message(recipient="main")`，`WriteClosure` 对应子 Journal 的单一 return。普通回复与结束通知有不同投递身份。`Deliver` 与 `Accept` 对应 [回传参数与结束投影](../../konden/assistant/subtasks.py)、[Host 消息路由](../../konden/assistant/host/supervisor.py)及 Journal 按身份接纳，父退出后仍能沿原身份恢复。

`RequestFinish` 与 `RequestReclaim` 对应持久结束请求，`closeIntent` 不随父崩溃丢失。`StopExecution` 抽象本线命令、Worker 连接与外部轮次全部停止；Host `_reclaim_child` 先停止命令、等待 Worker 离场、停止外部执行，再提交 return。`Recover` 从父自己的委派减去已结束关系恢复；空闲不是回收依据。Worker 接管时，结果不确定的操作仍保持未知。

模型只检查这些动作的抽象协议，不读取 Python。运行语义依据见[运行语义规约](../../docs/架构/运行语义规约.md)，真实应用依据见[子任务](../../docs/架构/运行/子任务.md)。

## 性质与有限范围

| 性质 | 保证 |
|---|---|
| `AtMostOnceAccept` | 同一回传身份只接纳一次 |
| `DispatchIsNotCompletion` | 委派不代表完成，收到的结果必须已有子事实 |
| `InterruptionStaysUnknown` | 中断后不重启，不报告确定结果 |
| `RecoveryFromOwnDelegations` | 父从自己的持久委派恢复关系 |
| `ReclaimIsExplicit` | 回收必须有明确结束依据 |
| `SuccessfulCloseReleasesResources` | 成功结束前执行资源已停止 |
| `CloseIntentIsDurable` | 结束请求不随父崩溃丢失 |
| `EventuallyReported` | 可推进传输且子最终愿意回复或结束时，结果最终到达 |

一个父、一个子、一次普通回复、一个资源组，最多一次父崩溃或子操作中断。`WF_vars(Transport)` 保证传输可推进，活性性质另以 `WF_vars(WriteReply)` 为条件；健康但持续沉默的子可以一直等待。配置保留原公平性与关闭死锁检查的设置。

多轮指令、人的窗口消息、真实进程终止、文件权限、Git 成果验收与磁盘格式升级均不由模型证明。未知中断的资源清理不属于成功回收性质。外部 ACP 的独立任务与权限协议另由实现回归保护。

## 既有回归与指定变异（2026-12-11）

统一入口 `python scripts/ci.py formal --model 7` 与还原后的同一命令均通过。Temurin 21.0.13.1+2，固定 tla2tools 1.7.4，单 TLC worker；生成 780 个状态，去重 285 个，八项性质通过。

`$statechart` 在仓库外副本使用同一 Java、TLC 与原配置，也通过八项性质。图合并为 12 个状态、18 条箭头，省略同标签内的 477 步。父退出、恢复、事实投递与接纳中不改变图标签的步骤被合并，模型检查没有省略它们。

指定模型负对照每次只改一项，在独立副本运行同一统一入口并用 `$statechart` 解读：

| 变异 | 预期性质与最短路径 |
|---|---|
| 删除 `Accept` 的身份去重条件 | `AtMostOnceAccept`，7 步：委派、创建、启动、写回复、投递、接纳、重复接纳 |
| 中断关闭改报 `failed` | `InterruptionStaysUnknown`，5 步：委派、创建、启动、中断、错误地登记确定结果 |
| `WriteClosure` 跳过资源已停止条件 | `SuccessfulCloseReleasesResources`，5 步：委派、创建、启动、要求结束、提前登记结束 |
| `CrashParent` 清空 `closeIntent` | `CloseIntentIsDurable`，5 步：委派、创建、启动、要求结束、崩溃丢失意图 |

四项均命中指定性质。重复接纳变异无界，图工具首错后对余下七项触及 100,000 状态限制，未算通过；未知改失败还触发 `DispatchIsNotCompletion`。其余变异的剩余性质均完成检查。

隔离源码先通过子任务生命周期回归。随后故意跳过 `_reclaim_child` 的外部停止，真实 ACP 子命令在回传后写出 `late-write`，同一回归失败；还原后再次通过。回归同时核对子命令停止、原结束身份、恢复后单次回传、未提交文件与 `.env` 保留。模型负对照、源码负对照与源码对应是三份独立证据。

原始报告、状态图、命令日志与源码负对照留任务 `.tools/verification/`。状态图可重新生成：复制本模型、配置与该目录的 `formal/view.mjs` 到仓库外临时目录，设置 `TLA2TOOLS` 为仓库已校验的 jar、`JAVA` 为 Java 21，再运行 `$statechart` 指向新输出目录。UI 与实际 Agent 的未验证范围见 PR 验收说明。

## 日落条件

如果父子协作移除，或委派、回传去重与显式结束全部下沉到已验证的统一协议，删除本模型。
