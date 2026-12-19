# 运行控制：运行中发送、停止与失败再试

## 单主线

发出耗时请求，趁「konden 正在输入」时点「请求停止」。在时间线与主线快照中查找停止请求，再核对助手实际停止了哪些工作。`web/src/App.tsx` 通过 `/api/send` 提交这条发言，不能据此断定进程已退出。可重试的中断另见[异常恢复](crash-recovery.md)。

## 旧版记录

控制正在执行的回合。来源：`Composer.tsx`（运行中 `停止`、`发送`）、`Conversation.tsx`（新消息接 `POST .../inputs`，携带 `interrupt=false`；`停止` 接 `POST .../cancel`；模型失败横幅 `执行已停止` 带 `查看详情`/`再试`；请求失败横幅 `操作失败`）、`ErrorNotice.tsx`、`ExecutionProcess.tsx`（结果不确定的调用显示 `中断`）、`konden/tools/builtin/command_execution.py`（`COMMAND_INTERRUPTED`）、`konden/assistant/host/supervisor.py`（`cancel_turn`/`retry`/`accept_input`）。用户侧没有「停止执行」按钮。

需求依据：[Web：对话与操作](../../../../docs/架构/入口/Web.md#对话与操作)、[平台与回收边界](../../../../docs/架构/能力/执行环境.md#平台与回收边界)、[子协作回收](../../../../docs/架构/运行/子任务.md#回收与资源)。输入接纳、当前轮停止、后台命令和子协作各有范围，停止不回退成果。

## Sub-features

- `stop`：运行中点 `停止`（aria-label `停止`）→ `POST /api/sessions/{id}/cancel`；取消当前轮，仍在前台等待的 `execute_command` 被中断（Linux 杀进程组，Windows 终止 Job）。已转后台的命令继续运行，需要在 Bot 资料的 `后台任务` 中点击该条的 `停止命令`，或用 `stop_command` 单独停止。
- `retry-after-failure`：模型请求失败后输入框上方出现红色横幅 `执行已停止。<失败原因首行>`，按钮 `查看详情`、`再试`；`再试` 同样走 `POST .../retry`。
- `send-while-running`：父正在执行时也用 `发送` 接纳新消息，同时保留独立 `停止`；旧工具尚未返回时也能接续新消息，已有子任务与命令继续运行。文字与附件随同一消息提交，重投不重复接纳。

## How to get to it (user POV)

- 请模型用 `execute_command`、`wait_seconds=30` 执行 `sleep 20 && echo LATE > late.txt`；Windows 用 `Start-Sleep -Seconds 20; Set-Content late.txt LATE`。在这 20 秒前台等待期间操作，避免转后台后才点停止。
- 模型失败：把 `connections.json` 中当前供应商的 key 临时改错后发一条消息。

## Driving it with the browser

- **停止长命令**：运行中点 `停止`。
  - (a) `late.txt` 不出现；进程表里没有该命令遗留的进程（只查本次命令，Windows 在本实例 web pid 的后代进程里查，见 crash-recovery 的进程查询）。
  - (b) `cancel` 返回 200；该调用徽标 `中断`；工具结果 `ok=null`、`code=COMMAND_INTERRUPTED`、`error` 为「命令被用户停止，可能已部分执行。」、`hint` 为「已捕获的输出不完整；续跑前先检查相关文件和外部状态，避免重复副作用。」，`data.output_is_result=false`。
  - (c) 工作区其他文件不变；被停之后不再发起新的工具调用。
  - (d) 对空闲会话调 `cancel` → 200，不增加会话暂停状态；已断线时 `停止` 禁用；请求发出后才断线可能显示 `操作失败。停止失败，请确认后端连接后重试。`。
- **停止时正在写文件**：`write_file`/`apply_patch` 是一次性写入，(a) 停止后文件是完整新内容或完整旧内容，不出现半截；(c) 之后的工具不再执行。
- **停止后的下一步**：当前轮取消后不继续旧决策链；新的用户消息、同事消息、群消息和后台结果仍按原规则触发处理。不存在持久会话暂停或会话级 `继续` 按钮。
- **失败后再试**：把 key 改错制造失败 → 恢复 key → 点 `再试`。
  - (a) 新回合成功；`GET` 中该用户消息只有一条，已完成的工具不重复执行。
  - (b) 失败时横幅文字以 `执行已停止。运行失败：` 开头；`查看详情` 打开错误详情页（标题 `执行已停止 · 错误详情`，有 `复制完整错误`）。
  - (c) 再试前 `session.last_error` 保持不变，刷新页面后横幅仍在。
  - (d) 已断线时 `再试` 禁用，重连后可点；请求发出后才断线可能显示 `操作失败。再试失败，请确认后端连接后重试。`。
- **运行中发送**：长命令仍在执行且工具尚未返回时，输入 `保留旧任务，先用 send_message 给 user 发 INTERJECT_OK，不要重跑旧命令` 并回车或点 `发送`。
  - (a) `GET` 中新用户消息只有一条，旧命令仍在执行且没有中断终局；释放受控命令后能取得真实完成结果。
  - (b) 一次 `POST .../inputs` 携带 `interrupt=false`，不请求 `cancel`；旧工具返回之前已出现 `INTERJECT_OK`。结果之后到达，仍接续报告一次。
  - (c) 已有历史和副作用保留，旧任务不重跑。新回复生成期间到达的旧结果进入后续判断，不混入已经开始的模型调用；新回复开始前已有结果则随新输入提供，不重复续步。
  - (d) 请求失败时错误显示在失败用户消息下方，提供 `重试`、`放回输入框`、`删除`。刷新后保留正文、已上传附件引用和文件元数据，不自动发送；尚未上传完成的文件需重新选择。窄屏也能用回车发送，按钮可访问名称为 `发送`。
- **等待子任务时插话**：委派任务仍在执行时，发送 `保留子任务，先回复 PARENT_INTERVENED`。
  - (a) 新消息入历史；已有子任务未被标为收回，不等子任务完成就能处理新指令。
  - (b) 入口始终为 `发送`。父回复 `PARENT_INTERVENED`；子任务仍能正常交回。
  - (c) 子任务去留由父的工具调用决定；独立 `停止` 仍收回全部未完成子任务。
  - (d) 改为要求父收回指定任务，核对实际 `stop_subtask` 调用及子会话出现结束事实并保留父给出的原因，普通回复和等待不代表结束；必须确认实际收回。

- **停止范围对照**：父有独立后台命令、子有前后台命令并写出标记时，再让父执行前台长命令。点父 `停止` 应结束父前台并回收子资源，父独立后台继续，已写标记保留；回收失败须暴露。最后单独停止父后台，按精确进程身份核对，不能只看按钮消失；见 [subtasks-parallel](subtasks-parallel.md)。macOS 只承诺进程组范围，主动脱离的程序不能据此声称已收回。

## Gotchas

- 2026-11-10 需求对齐（`origin/main@bab1ca4b`，Windows 隔离 Web／Chrome、真实 DeepSeek；终端为独立 ConPTY）：父收到子回复仍保留协作，页面停止使两子 closed，文件保留，停止按钮消失。父独立后台与子前后台组合、回收失败未重验。证据与原始记录留在本地 `.tools/verification/requirements-20261110114551-evidence/`；本轮没有修改产品代码。

- 2026-10-26 增量：Windows Chrome 1440×900、独立 home/端口、受控本地模型。长命令工具返回前的两次插话均已回复，旧进程继续；释放后真实完成通知与最终报告各一次。结果在插话生成期间到达、连续插话后的结果保护、停止与未知结果恢复由自动化验证。未调用真实供应商模型，未重验窄屏、TUI、macOS/Linux。证据 `.tools/human-input/ui-run/evidence/`。

- 2026-10-22 打断并发送增量：Windows Chrome、隔离 home、真实 DeepSeek，1440×900 点击和 390×844 回车均在前台长命令运行中提交新指令。旧命令留下 `COMMAND_INTERRUPTED`，后续文件未生成；模型直接回复指定标记，`paused=false`，不需要继续。窄屏无页面横向溢出。重投不再次打断及冲突输入由进程测试验证；未验证 Linux、MCP 长调用或独立后台命令停止。完整证据留在本地 `.tools/interrupt-evidence/`。
- 2026-10-22 子任务保留增量（旧显式报告协议的历史记录，状态字段与报告方式已被自然回复协议替换）：同样使用隔离 Web、Windows Chrome 与真实 DeepSeek，等待子任务时从 `打断并发送` 提交保留要求，父约 1.5 秒后回复 `PARENT_INTERVENED`，同时 `has_active_subtasks=true`、`paused=false`，子任务未被收回。另一次在新子任务运行中要求收回，父实际调用 `stop_subtask`，观察页与 GET 均显示已收回和用户给出的原因，`cancelled=true`。首次收回尝试撞上子自然结束，不计作收回通过。选择性收回一个、另一个正常报告和独立停止全部收回由进程测试验证；本轮未重验代码项目写入、后台命令停止与其他平台。证据留在 `.tools/interrupt-adjust-evidence/`。

- 进程级中断按平台核对：Linux／macOS 在 `konden/execution/process_posix.py`（`os.killpg(..., SIGKILL)`），Windows Host 命令在 `konden/execution/process_win.py`（`TerminateJobObject`），分别实机验；macOS 仅承诺进程组范围。
- `重试` 分别用于失败消息接纳和附件上传；回合执行失败的入口是 `再试`，三者不要混淆。
- 提示只写 runtime 真知道的：被用户停止、可能已部分执行、续跑前先检查现场。不要求给出退出码、耗时等细节。
- 中断后计划仍显示 `in_progress` 不算问题（见 work-plan）。
- 需要 `live_model_ready`；`sleep` 时长保持短。
- 历史 live 状态：部分（r2 2026-10-12，main@ee3e38d）：`cancel` 能中断 `sleep` 且 `late.txt` 不生成；当时界面只有「暂停」。2026-10-18 Windows live（deepseek-flash）：停止长命令（`COMMAND_INTERRUPTED`、`late.txt` 未生成、`paused=true`）、运行中发送的排队行与 `退回编辑栏` 通过；停止后不出现 `继续`（见上「停止后的下一步」）；失败后 `再试` 未驱动。

- 2026-10-20 维护实测（`origin/main@32860f6`，Windows Chrome/ConPTY，隔离 home）：20 秒前台命令中点停止，COMMAND_INTERRUPTED、paused=true，late.txt 未生成；后台命令运行时新消息得到回复，停止前台后后台仍继续。继续处理完成事实通过。单独停止后台时命令恰好自然结束，不能记作该路径通过；排队退回未重验。

- 2026-10-22 全量维护（`origin/main@4c000ca`，Windows Chrome/ConPTY，隔离 home、真实 DeepSeek）：子助手已回复但协作未结束时，父空闲显示发送与停止；显式回收后停止消失；认证失败再试通过。

- 历史（会话暂停机制现已移除）：2026-10-23 执行停止更名验证：Windows Chrome、隔离 home、真实 DeepSeek；页面点击停止后 `session.execution_stopped=true`，同事私信仍送达但收件人不推进；待处理事项 `kind=stopped` 显示「执行已停止，有未处理的消息。继续后才会处理。」。点击继续后标记清除并处理输入。例行任务暂停状态未改，群聊与子任务页面本轮未重验。证据 `.tools/recovery-fixes/stop-rename-web/`。

- 2026-10-23 移除持久暂停验证：Windows Chrome、隔离 home、真实 DeepSeek：页面打断生成中的当前轮，后续同事私信自动触发新的决策，无需人工继续。当前轮取消与新消息处理、子任务保留/回收、错误再试由进程回归覆盖；未重验全部命令终止平台。证据 `.tools/recovery-fixes/remove-stop-web/`。
