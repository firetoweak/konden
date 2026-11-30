# 并行结果收口与调用配对

## 维护基线

源码同步提交：`34981acdeb69db2483ffb0f332ef114f318b7813`。首次维护起点：`2727da792ccc38c72929dfff272528ec686bd7b7`。2026-11-29 按[项目验证技能](../../.claude/skills/verify-konden-formal/SKILL.md)复核，结论为 `in sync`。已读 `dcd8ebe0`、`dc7bdd65`、`930f8c0f`、`5cbfef9f`：澄清、被拒模型响应和控制事实的呈现改变，通用授权路径删除，但已提交调用的分组收口、最后相关结果续步和按身份配对未变。模型与配置未改。

原始与恢复后的统一 TLC、`$statechart` 均通过，1,809 个去重状态。模型提前续步变异命中 `OneFollowUpPerGroup`。源码提前续步变异在旧回归中仍绿：其检查时刻未等第一条结果落账；改用真实 SQLite 的最小复现，在第一条 Outcome 已提交、兄弟命令仍运行时，捕获了错误的 `RUNNABLE`。源码错配调用身份变异另被现有上下文回归捕获。恢复后语义与上下文两个文件共 37 项、6 个子测试及 SQLite 复现通过。原始记录在任务 `.tools/formal-source-sync/04/`，没有把旧测试的绿当作有效负对照。

## 实现与范围

`Receive` 按到达顺序接纳结果并判断相关命令是否收齐，`Output` 单独保留部分输出。`ProtocolPairs` 用调用身份配对已知结果，为尚未返回的调用生成等待占位。续步选择见 [StateProjector](../../konden/runtime/state.py)，提供给模型的协议消息见 [上下文投影](../../konden/assistant/context/projection.py)。

一个 Step 有三个调用，其中两个要求继续判断，一个只留结果。允许任意结果顺序，每个调用最多展示一次部分输出，终局可为成功、已知失败或收口后的未知。检查对象是由本组工具结果独自触发的决策。人的插话和领域恢复后补交的真实结果另有续步规则。

`Relevant` 取已提交 Command 的 `decision_on_outcome`，不取原工具绑定默认值；`ends_step` 对整批的影响在提交前已经冻结。`Receive` 对应 `_apply_outcome`／`_apply_orphaned` 后的 `_requires_decision` 与 `_parallel_decision_group_closed`，后者再核对后续事实，只有最后相关终局取得续步权。`ProtocolPairs` 对应 `_project_step` 按 Step 一次构造可见调用及每个同身份结果，占位 `NOT_STARTED`／`NO_RESULT_YET` 的 `ok` 为 null；部分输出不等于终局。隐藏投递通道不算模型的可见 Calls，外部事实唤醒和实际模型接口接受情况不从本检查外推。

## 检查的性质

`OneFollowUpPerGroup` 和 `WakeAfterGroup` 合起来要求所有相关调用收口时恰有一次续步。`NoPartialAsTerminal` 区分输出证据与已收口结果，`NoWakeForIrrelevant` 限制唤醒来源。`EveryCallPaired` 检查每次投影中调用与结果身份一一对应，在结果处理弱公平且运行最终收口的前提下，占位最终获得可配对的终局。

## 实测与变异复核

在仓库根目录运行 `python scripts/ci.py formal --model 4`。Windows、Temurin 21.0.13.1+2、tla2tools 1.7.4、单个 TLC worker，生成 2,102 个状态，去重后 1,809 个。本轮返回码和耗时见任务原始记录。

在模型临时副本中，把 `Receive` 中的 `closes` 改成 `c \in Relevant`，使每个相关结果都触发续步。用同一条命令运行，TLC 报告 `OneFollowUpPerGroup`。第一个相关结果到达时另一个仍在运行，TLC 在第 3 个状态就发现提前续步。原模型复核运行通过。

## 日落条件

如果工具不再并行收口，或同一协议层已经同时验证按身份配对与成组触发，删除本模型。
