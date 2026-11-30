# MCP 连接所有者、失效与清理

## 维护基线

源码同步提交：`e3d65dfd6e6babaec3c7b6740a2772c68e135e9d`。首次维护起点：`a27fd67d2cc0faa70a8a9beb1c05c5be90ac56ed`。2026-11-29 按[项目验证技能](../../.claude/skills/verify-konden-formal/SKILL.md)复核，结论为 `in sync`（本模型声明范围）。已读后续覆盖源码提交 `3fae2f87`：删除终端专属资源／提示词接口，没有改变连接建立、接纳、失效或错误归还。

原模型及 `$statechart` 均通过，去重 1,000 状态，超出完整图预算；指定模型变异命中 `FailuresBothReported`，最短为建立连接、启动失败、清理再次失败三步。隔离源码去掉清理错误的归还后，既有回归明确因缺少 `close TLS` 失败；恢复后 44 项实现回归通过。未把模型变异当作实现证明。原始记录在任务 `.tools/formal-source-sync/09/`。

## 实现与范围

2026-11-30 随 #326 复核为 `in sync`。stdio 新增请求时限，与 HTTP 共用配置；SDK 超时仍走既有已知传输错误、标记不可用及失效回收路径，不改变 owner、接纳、代次或清理动作，因此模型和配置不变。请求计时、服务端副作用与调用是否完成不在本模型内，由真实 stdio 回归核对结果未知、会话不挂起、不自动重试及后续显式调用重连。

统一 TLC 与 `$statechart` 均通过，仍为 1,000 个去重状态，超过完整图的 500 状态预算；正向未生成图，没有未检查性质。指定模型变异命中 `FailuresBothReported`，最短路径为建立连接、启动失败、清理再失败，共 4 个状态。隔离源码吞掉清理错误时，既有回归因缺少 `close TLS` 失败；另移除 SDK 的请求时限，真实 stdio 用例被外层验证时限中止而失败。还原后两类实现回归及原模型、视图均通过。原始证据在本任务 `.tools/issue-326/formal/`。

`Open` 建立物理连接及其 owner，`Started` 与 `Adopt` 分开，允许失效、关闭或另一候选先到。管理器选中可复用连接以后，迟到的连接进入清理。`StartFailed` 和 `Cleanup` 分别保留启动与整理错误。对应 [McpClientManager 和 _SdkConnectionOwner](../../konden/mcp/client_manager.py) 和 [生命周期错误用例](../../tests/mcp/test_lifecycle_errors.py)。

`Open` 对应 owner 构造时一次创建 Task，`Started` 对应 ready 回执，`Adopt` 对应 `_ensure_connection` 在管理器锁内核对关闭、代次与已有缓存后接纳；`Invalidate` 在线性化点增代次并移除缓存。`CloseManager` 对应 `aclose` 在锁内清空缓存，源码提前置关闭标志以拒绝新入口；不把等待取得该锁的关闭请求当作已完成关闭。`Call` 表示取得连接而非远端工具已完成。`Cleanup` 合并 owner 启动收尾与运行收尾中保留原错误和清理错误的过程。

一个 server 记录，最多两个物理句柄、两次失败和一次失效。两个句柄可表示一次重试，也可争用一次发布机会。源码在管理器锁外打开连接，允许同一 server 同时有两个候选 owner；唯一性属于物理句柄和已发布缓存。这条模型只检查新取得句柄的调用，已借出的请求、SDK 传输与异常组的嵌套顺序留给运行时检查。

## 检查的性质

`OwnerStartsOnce` 同时检查每个物理句柄至多启动一个 owner 和至多发布一个可复用句柄。`FailuresBothReported` 对比实际发生的错误与关闭完成时报告的错误。`CloseIsFinal` 覆盖关闭后的可用性，`NoReuseAfterInvalidate` 对照打开时与新调用取得连接时的代次。

## 实测与变异复核

在仓库根目录运行 `python scripts/ci.py formal --model 9`。Windows、Temurin 21.0.13.1+2、tla2tools 1.7.4、单个 TLC worker，生成 2,481 个状态，去重后 1,000 个。本轮返回码和耗时见任务原始记录。

在模型临时副本中，在 `Cleanup` 中将 `primary \cup cleanup` 改为 `IF primary = {} THEN cleanup ELSE primary`，使两次失败同时发生时只保留启动错误。用同一条命令运行，TLC 报告 `FailuresBothReported`。启动失败，清理再次失败，返回中缺少清理错误，共 4 个状态。原模型复核运行通过。

如需复核 server 级唯一性的边界，在临时副本的 `.cfg` 增加 `INVARIANT OneOwnerPerServer` 并重跑同一命令。原始动作连续打开两个候选，TLC 在第 3 个状态给出反例；两个候选都尚未发布。

真实管理器的补充核对使用两个同时请求同一 server 的调用，在 SDK 打开入口等待两个 owner 均到达后再放行。两个调用获得同一缓存句柄，两个 owner 中只有胜出的一个仍存活。

## 日落条件

如果 SDK 接管整个 owner 生命周期，并已有验证覆盖并发取得、失效、关闭和双错误传播，删除本模型。
