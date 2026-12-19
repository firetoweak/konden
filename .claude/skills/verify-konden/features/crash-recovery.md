# 异常恢复

## 单主线

依据[运行语义规约](../../../../docs/架构/运行语义规约.md)和[多活跃会话](../../../../docs/架构/运行/多活跃会话.md)。从「消息」发起一次可控的模型失败，确认页面出现「重试」，可重试原输入或换话题。比对 GET /api/conversation 的 messages、failure 和 busy，输入只出现一次。用可重复的本地模型替身时标记证据类型。

先在没有在途工作的隔离主线验证空闲 Worker 退出。确认宿主健康后，核对 `failure` 和「执行意外中断」提示。点「重试」，检查 `failure` 清空、原有 `messages` 不变，再发送新消息验证能继续交流。见 `konden/assistant/host/session_host.py` 的 `worker_exited`。

在途命令另测。隔离项目中用一条追加标记后等待文件的命令，确认只失去执行进程时能接回原操作。完整重启沿用原 home 和项目，确认结果不明的操作没有重跑。仅在隔离实例中操作已确认身份的进程。

## 旧版记录

进程被杀、断网、模型 API 出错之后，会话能否正确续上：journal 状态、执行一半的工具、控制提案、重连后的界面、再试不重复。

需求依据：[Runtime：副作用与恢复](../../../../docs/架构/运行/Runtime.md#副作用与恢复)、[会话进程与恢复](../../../../docs/架构/运行/多活跃会话.md)、[运行语义规约](../../../../docs/架构/运行语义规约.md#五条约束)。原操作身份用于核对，未知保持未知，不能因进程死亡猜结果或重跑副作用。

入口与观测说明（2026-10-18 核对；验收预期以需求依据为准）：
- **进程结构**：Web 进程内的 `HostSupervisor`（`konden/assistant/host/supervisor.py`）为每个会话用 `multiprocessing` spawn 起 Worker 子进程（命令行含 `spawn_main`）；Worker 在父进程退出后自行退出（`host/spawn.py` 的 `parent_process().join()`）。Worker 失败经 `report_worker_failures`（`konden/channels/web/app.py`）发 SSE `session_failed`，文案 `Session 进程失败：...`，同一文案也记为该会话的 `last_error`。
- **重启恢复**：Web 启动时自动推进仍可运行的顶层会话；顶层即使已静止，仍恢复未结束的子任务、已提交的控制准备和已批准但尚未开始的控制执行。未知命令结果交给模型观察并决定后续动作，无需人工点击继续。子会话由父恢复时带起，未批准的控制操作仍等人，已开始而结果未知的操作不由系统重试。
- **执行一半的工具**：journal 已记 attempt 但无结果的命令处于 `CommandPhase.UNKNOWN`（`konden/runtime/state.py`）。新 Worker 接管或 Web 启动时，`SqliteJournal.prepare_recovery` 为每个未完成 attempt 追加 `command.attempt.orphaned`（不是 Outcome，状态仍 unknown）；之后新消息不再被它挡住，接管时先找回已完成的真实命令结果；仍无法确认的调用以 `NO_RESULT_YET` 如实进入后续模型判断；重启自动恢复可运行会话，Web 没有会话级 `继续` 按钮。给模型的投影 `NO_RESULT_YET`（`konden/assistant/context/projection.py`）：error「这次调用已经开始但没有结果，原因未知。它可能仍在运行，也可能已部分执行（<name>）。」，hint「你可以不等这个结果就回应用户的新消息。不要重复提交调用，也不要假定它已成功。在基于这项未完成的工作采取行动或重试之前，先检查相关文件、外部状态和正在运行的操作。」。Web 中该调用状态 `unknown`、徽标 `中断`，错误文字 `执行已开始，但未取得最终结果，原因未知，可能已部分执行`（`konden/assistant/conversations.py` 的 `UNKNOWN_TOOL_ERROR`）。**不会自动重试**。子任务同理（`record_interrupted_return`）。
- **消息去重**：外部输入按 `(delivery_source, delivery_id)` 唯一（`konden/runtime/journal/sqlite.py`）；同一 `delivery_id` 同内容重发返回已有事件。不同内容在 Assistant 输入边界转为 `InputConflict`，经 IPC 回传，Web 返回 409；不新增事件、不使 Worker 失败。
- **模型错误**（`thinllm/chat_completions.py`、`konden/assistant/failures.py`）：超时为 `connect=10, read=60, write=30, pool=10` 秒。408/425/429/500/502/503/504 与 `httpx.TransportError`（含 `ReadTimeout`、`ConnectTimeout`、连接被拒）→ `LLMTransientError`，**仅在流尚未开始时**按 0.5/1/2 秒重试 3 次（共 4 次尝试）；收到任何一行后就不再重试。401/403 → `模型认证失败：登录凭据无效，或当前账号无权访问配置的模型……`；`context_length_exceeded` → `模型输入超出上下文限制`；Chat Completions 流没有 `[DONE]`、或 Responses 流没有 `response.completed` → `模型响应不符合约定`；空回复 → `模型这一拍没有给出可用回复或工具调用。下一条消息会从同一触发重试。`。长期 Bot 没有工具调用时，自动选择模式至多纠正一次；仍无工具调用则明确报告缺少工具调用，说明普通正文不表示消息投递或休息，不能按成功结束验收。原生 required 模式没有这次纠正；轨迹留证见 [execution-trace](execution-trace.md)。
- **失败可见与再试**：已识别的模型失败只停该会话，SSE `session_failed` 与 `last_error` 文案均为 `运行失败：<原因>`（`konden/assistant/runner.py`）；界面横幅 `执行已停止。运行失败：…`，按钮 `查看详情`、`再试`。`last_error` 只在 Web 进程内存里，刷新页面仍在，重启 Web 后消失。`再试` 沿用原待处理输入，不新增用户消息、不重复已完成工具。
- **定时任务**：`konden/automation/recovery.py` 只补全重启前处于 UNKNOWN 的 `schedule_once`/`cancel_schedule` 调用；定时本身的持久与触发见 scheduling。


## Sub-features

- `kill-web`：`kill -9` Web 进程后同 home 重启。
- `kill-worker`：只杀某会话的 Worker 子进程。
- `network-loss`：模型请求期间断网（连接被拒 / 丢包）。
- `model-errors`：超时、429、5xx、流被截断、无效 key。
- `resend-idempotent`：同一 `delivery_id` 重发不重复。
- `ui-reconnect`：重连后界面与 journal 一致。

## How to get to it (user POV)

- 用户视角就是「程序崩了 / 网断了 / 模型报错了，重新打开页面继续用」。驱动方法是在 shell 里制造故障，然后在浏览器里看结果。
- 模型错误用本地假服务：把一个供应商的 base URL 指到 `http://127.0.0.1:<port>`，用小 HTTP 服务按需返回 429/500/截断流/401/不回应。
- 只杀本实例的进程（`$RUN_DIR/web.pid` 来自 `../SKILL.md` 的启动步骤），不要按名字批量杀：
  - Linux：`web=$(cat "$RUN_DIR/web.pid")`；Worker 列表 `pgrep -a -P "$web" -f spawn_main`；杀 Web `kill -9 "$web"`；杀某个 Worker `kill -9 <上面列出的 pid>`。
  - Windows（PowerShell）：
    ```powershell
    $web = [int](Get-Content "$env:RUN_DIR\web.pid")
    $tree = @($web) + @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$web" | ForEach-Object ProcessId)
    Get-CimInstance Win32_Process | Where-Object { $tree -contains $_.ParentProcessId -and $_.CommandLine -like '*spawn_main*' } | Select-Object ProcessId, ParentProcessId, CommandLine
    ```
    （第二层是为 venv 的 `python.exe` 转发进程留的。）杀 Web `Stop-Process -Id $web -Force`；杀某个 Worker `Stop-Process -Id <上面列出的 ProcessId> -Force`。
  - 要杀特定会话的 Worker 时，保证当时只有这一个会话有 Worker（只开这一个会话、先等其他 Worker 空闲退出），列表里只剩一条再动手。

## Driving it with the browser + shell

记录故障前的基线：`sqlite3 <会话 journal.sqlite> 'select count(*) from events'`、工作区文件哈希、上面的 Worker 列表。

- **kill -9 Web（工具执行中）**：让模型 `execute_command` 跑 `sleep 30 && echo DONE >> out.txt`，运行中杀 Web，同 home 重启。
  - (a) 该命令状态 `unknown`（`GET /api/sessions/<id>`），界面徽标 `中断`；模型自动读到 `NO_RESULT_YET`。原命令不被系统重放；核对模型之后主动选择的行为，不能把模型新发的命令误判为系统重放。
  - (b) 重启后侧栏底部从 `正在连接…` 变为 `已连接`；会话自动续跑，没有会话级 `继续` 按钮。
  - (c) 其他会话 journal 不变；工作区里与该命令无关的文件不变；重启前记下的 Worker、命令及其后代进程都已退出，不继续写 journal 或任务文件。Linux 包含脱离原进程组的普通后代。
  - (d) 待模型处理未知结果并静止后再次重启两次，不重复调用模型或原命令；由模型自行核对现场并决定下一步，清理旧进程不等于操作没有产生副作用。
- **kill -9 Worker**：只杀 Worker。(b) SSE `session_failed`，界面横幅 `执行已停止。Session 进程失败：...`，按钮 `再试`。(a) 点 `再试` 或再发消息时 Worker 重新拉起，历史完整。(c) Web 进程与其他会话不受影响。(d) Web 已断开时 `再试` 禁用，重连后才可点击；请求发出后才断线可能显示 `再试失败，请确认后端连接后重试。`。
- **断网**：
  - 连接被拒（base URL 指向不监听的端口）：(b) 约 3.5 秒（0.5+1+2 秒重试等待）后横幅 `执行已停止。运行失败：模型服务暂时不可用：... transport failed`。
  - 丢包（`iptables -j DROP` 等，连接不上也不回绝）：(b) 约 4×10 + 3.5 ≈ 43.5 秒后出现同类失败。
  - (a) SSE 与会话 `last_error` 报告失败，journal 保留原用户输入且没有最终助手消息；模型失败状态本身不写入 journal。(c) 用户消息只有一条。(d) 恢复网络后点 `再试` → 同一触发重跑，`GET` 里该用户消息仍只有一条。
- **429 / 5xx（流开始前）**：假服务前两次 429、第三次正常 → (a) 回合成功，只有一条助手回复。四次都 429 → (b) `运行失败：模型服务暂时不可用：<provider> 429: ...`。
- **流中断**：假服务先发几个 `data:` 块再断开，省略 `[DONE]`。(b) 观察 `模型响应不符合约定：model stream ended without the [DONE] marker` 或传输错误，请求不自动重试。(a) 长期 Bot 私聊只显示已显式交付的消息，未完成正文不会变成新消息。支持正文预览的入口另核对 `preview.aborted`。
- **超时**：
  - 假服务接受请求但一行都不回：读超时算临时错误且流未开始，会重试 → (b) 约 4×60 + 3.5 ≈ 243.5 秒后才出现失败横幅；期间界面保持运行中，不得永久转圈。
  - 假服务先回一行再停住：流已开始 → 最后一行后约 60 秒失败，不重试。
- **无效 key**：(b) `运行失败：模型认证失败：登录凭据无效，或当前账号无权访问配置的模型。请检查个人目录 connections.json 中的供应商设置；ChatGPT 订阅可运行 python -m thinllm auth chatgpt 重新授权。` (c) 不重试，响应与日志中不出现 key 明文。(d) 刷新页面后横幅仍在；恢复配置后点 `再试` → 同一触发重跑，不重复用户消息。
- **重发去重**：保持有效 SSE 连接，把一次 `POST .../inputs` 原样重放（同一 `delivery_id`）。(a) `GET` 中消息只有一条，journal 事件数不变。(b) 重放返回 2xx。(c) 会话不新开回合。(d) 同一 `delivery_id` 但改了 `text` 重放 → 409，`detail` 为「该消息编号已用于不同内容，请重新发送消息。」；事件数不变、无失败横幅，新消息仍能得到回复。失效连接的 409 不算冲突验证通过。
- **重连界面**：每个故障后刷新页面，(a) 主线转录、步骤状态、子任务卡片与 `GET /api/sessions/<id>` 一致。重新打开该子任务，对照 `GET /api/sessions/<id>/subtasks/<command_id>` 的 `conversation.work_plan` 核对该任务计划。

- **Host 尚在时核对原命令**：命令写 START、等待后写 DONE，仅退出 Worker 而保留 Host；恢复后按原 command_id 取得真实结果，START／DONE 各一次，不重新执行。清除旧预览、不补造工具终态，其他 Bot 不受影响；与 [realtime-events](realtime-events.md) 合并观察。Host 也退出且无可靠结果时仍保持未知，不用这个已知结果场景代替。

## Gotchas

- 认证失败演练先加载可用模型目录，再临时失效隔离连接并立即发送；若先出现目录认证失败、发送禁用，记录为目录阶段拦截，恢复到已知可用页面后重做，不将它当作“执行失败后再试”通过。

- 2026-11-10 需求对齐（`origin/main@bab1ca4b`，Windows 隔离 Web／Chrome、真实 DeepSeek；终端为独立 ConPTY）：先加载可用目录，再失效隔离 Key：认证失败刷新保留，恢复后再试成功，原用户输入仅一条。杀进程、429、断流及未知副作用恢复未重验。证据与原始记录留在本地 `.tools/verification/requirements-20261110114551-evidence/`；本轮没有修改产品代码。

- 已修复（2026-10-20 live）：修改消息内容后沿用原 `delivery_id`，修复前复现 500 + Worker 失败，修复后返回输入冲突 409，原事件不变。IPC 只回传指定操作的已知输入/授权错误；未知异常仍作为失败暴露。
- 疑似问题：流开始判定太早。收到任何一行（包括空行/keep-alive）就置 `stream.started`，之后的 5xx/断流/读超时不再重试；`Retry-After` 头没有被读取。
- **已登记边界与未知异常分开**：通用工具 handler 已在架构测试中登记，普通 `Exception` 返回可见的 `TOOL_HANDLER_ERROR`，不作为 Worker 崩溃路径；具体例外见 [工具编码回合](tool-coding-round.md#gotchas)。其他未登记的内部异常、持久化损坏仍原样暴露，不能据这个例外增加兜底。
- 已知入口错误包括失效连接 409、空消息 422；控制提案的决定与冲突按 [extensions](extensions.md) 单独核对，不再套用已删除的通用授权状态码。HTTP 未知错误可返回已登记的脱敏 500 响应，原始异常仍保留在服务日志；这不是把内部契约违规或持久化损坏降级为普通可继续失败。
- `last_error` 不持久：重启 Web 后失败横幅消失，这是当前实现；"刷新后仍可见"只针对不重启的刷新。
- 重启后无需点继续。认证错误、模型调用失败等仍如实显示错误及再试入口，不做无限重试。
- Windows 上 Worker 在 Web 进程的 kill-on-close Job 里，随 Web 一起退出；仍用上面的进程查询确认没有残留。
- 这些测试会故意破坏环境，只在临时 `KONDEN_HOME` 与临时工作区里做。
- 历史 live 状态：部分（2026-10-12，修复后）：模型失败可见与再试经隔离 API 注入认证失败验证（`.tools/verification/fixapi-20261012/`），kill -9 后工具不重复执行通过；真实 UI、真实供应商 429 未验。2026-10-18 按源码改写，未重新 live 验证；同日删除随文件服务移除的沙箱进程与挂载清理条目。
- 历史 Worker 卡死（2026-10-18 Windows live）在 `origin/main@32860f6` 的 2026-10-20 实测未复现：前台命令先写 START、等待 25 秒、再写 DONE，期间只杀 Worker；页面显示失败，点「再试」得到最终回复，START/DONE 各一行。Host 仍持有命令时可继续完成，恢复可补回其真实 Outcome，不能把「命令必须随 Worker 死亡」当判据。本次不代表 Host 同时死亡或所有工具的恢复路径已验证。

- 2026-10-20 维护实测（`origin/main@32860f6`，Windows Chrome/ConPTY，隔离 home）：隔离连接临时无效 key 后出现认证失败、查看详情和再试；恢复连接并点再试得到 AUTH_RECOVERY_OK，GET 只有一条原用户输入，错误清除。该轮未重验杀 Web/Worker、去重冲突、429/超时矩阵；Worker 与去重冲突的后续实测结论见本文件。

- 2026-10-20 产品修复实测：Windows Chrome、真实模型、隔离 home；同内容重放 200、异内容 409、事件数不变、后续页面发消息得到 INPUT_REPLAY_OK。证据在本地 `.tools/verification/worker-crash-20261020/evidence/`。429/读超时、待授权跨重启与杀 Web 矩阵本次未重验。

- 2026-10-22 全量维护（`origin/main@4c000ca`，Windows Chrome/ConPTY，隔离 home、真实 DeepSeek）：隔离配置无效 key 触发认证失败，刷新横幅仍在，恢复配置后再试成功且原输入仅一条；杀进程、断网、429 和未知命令恢复未重验。

- 2026-10-22 恢复修复增量：Windows 隔离 Web、真实 DeepSeek，同一例行触发已被处理后模拟源头送达确认丢失，强制结束本实例并按原 home 重启；补投沿用原内容与身份，事实和模型决策均未增加，Chrome 刷新后历史、项目和执行记录一致。旧触发由脚本准备，未等待自然时钟；前台未知命令、子任务及群调度的恢复矩阵本轮未重验。证据在本地 `.tools/recovery-fixes/verification/evidence/`。

- 2026-10-23 移除持久暂停验证：Windows Chrome、隔离 home、真实 DeepSeek：页面发起前台命令写 START 后等待；在 START 落盘处强制结束本实例 Web，正常入口重启后未点击继续或发送新输入，模型自动读到未知结果，自主读取文件并延迟复查。原写入命令只有一次、START 一行、DONE 不存在。静止后再次重启，四份 Journal 事件数完全不变。进程回归另覆盖正常关闭、强杀、前后台命令与连续两次重启。证据 `.tools/recovery-fixes/remove-stop-web/`。
