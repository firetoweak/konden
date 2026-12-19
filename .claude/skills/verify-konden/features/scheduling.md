# 定时唤醒

## 单主线

请主线实际登记一项带唯一标记、不会在测试期间到期的提醒。打开「设置」→「任务计划」→「一次性提醒」，对照 `GET /api/plans` 的 `reminders` 核对内容和本地时间。点「取消提醒」并确认，刷新后核对该项消失。议程文字不能证明已登记。到期投递另验。

## 旧版记录

助手可用 `schedule_once` 安排一次性稍后提醒，用 `cancel_schedule` 取消；等待期间输入框上方显示倒计时一行。来源：`konden/automation/tool.py`（工具参数与结果）、`konden/automation/once.py`（`OneShotSchedules` 存储、`OneShotClock.run` 触发循环、事实 `automation.time_reached`）、`konden/automation/recovery.py`（只补全重启前 UNKNOWN 的 `schedule_once`/`cancel_schedule` 调用）、`konden/assistant/host/supervisor.py`（`_deliver_scheduled`、`schedule_changed`）、`konden/assistant/conversations.py`（`waiting_until`）、`ScheduledWait.tsx`。存储 `$KONDEN_HOME/state/automation.sqlite`。

需求依据：[自动化：一次性唤醒](../../../../docs/架构/运行/自动化.md#一次性唤醒)、[Web：展示状态的来源](../../../../docs/架构/入口/Web.md#展示状态的来源)。定时安排不新建会话，取消与恢复沿原身份，归零和送达不证明工作完成。

## Sub-features

- `schedule`：`schedule_once`，参数 `delay_seconds`（整数 1..31536000）与 `purpose`（必填非空字符串），只接受这两个参数；成功结果 `code=SCHEDULED`，`data` 含 `schedule_id`、`due_at`、`purpose`。
- `wait-indicator`：会话 `waiting_until` 非空时，输入框上方一行时钟图标 + 等宽英文 `Waiting up to MMm SSs`，到点后 `Scheduled time reached…`；不是时间线卡片。
- `fire`：到点后向会话投递事实 `automation.time_reached`（含 `schedule_id`、`purpose`、计划时间），开启新一轮。
- `cancel`：`cancel_schedule`，结果码 `CANCELLED`/`ALREADY_FIRED`/`NOT_FOUND`（只有 `CANCELLED` 时 `ok=true`）。
- `persist-across-restart`：未投递的定时存在 sqlite 里，重启后触发循环从 `next_pending` 接着等。

## How to get to it (user POV)

- 请 Bot 用 `schedule_once` 安排 60 秒后的提醒，将「到期后用 send_message 给 user 发 WOKE_UP」写进用途。

## Driving it with the browser

- **安排与触发**：
  - (a) `sqlite3 $KONDEN_HOME/state/automation.sqlite 'select schedule_id,due_at,fired_at,delivered_at from schedules'` 出现一行，`fired_at`、`delivered_at` 为空；`GET /api/sessions/<id>` 的 `waiting_until` 等于该行 `due_at`。到点后该行**不删除**：先写 `fired_at`，投递后写 `delivered_at`；`waiting_until` 变回 null。
  - (b) 工具结果为 `code=SCHEDULED`，输入框上方出现 `Waiting up to 00m 5xs`。安排和投递后都有 `schedule_changed`。约 60 秒后 `automation.time_reached` 触发新一轮，核对给 `user` 的显式消息含 `WOKE_UP`。
  - (c) 无用户输入也会触发，但只触发一次（`delivered_at` 写入后不再投递）；侧栏不永久停在运行状态。
  - (d) 让模型调用 `schedule_once` 不带 `purpose`（或 `delay_seconds=0`）→ `ok=false`、`code=INVALID_ARGUMENT`，`automation.sqlite` 不新增行。
- **取消**：安排后发 `请取消刚才的定时`。(a) `schedule_cancellations` 表出现一行 `code=CANCELLED`；`schedules` 行仍在、`fired_at` 为空；`waiting_until` 变回 null。(b) 工具结果 `code=CANCELLED`、`ok=true`；倒计时消失；SSE `schedule_changed`。(c) 到点后没有新一轮。(d) 对已触发的定时取消 → `ALREADY_FIRED`；对不存在的 id 取消 → `NOT_FOUND`，两者 `ok=false`。
- **重启后仍触发**：安排 120 秒，30 秒后杀掉服务（命令见 crash-recovery）并用同一 `KONDEN_HOME` 重启。(a) 重启后 `schedules` 行仍在、`delivered_at` 为空，`waiting_until` 不变；到点后写入 `fired_at` 与 `delivered_at`。(b) 页面重新显示倒计时；到点后会话多一轮。(c) 只触发一次。(d) 重启后丢失或触发两次 → 记为问题。

- **取消与跨到期恢复**：安排两项短定时，取消一项，停止 Host 并跨过另一项到期后重启。未取消项按原身份仅补投一次，取消项不恢复；重复取消认回原结果。登记／取消已发生但确认丢失时只认回原操作，不新建安排。分别记录倒计时归零、触发接纳与实际回复，不能相互推断。

## Gotchas

- 2026-11-10 需求对齐（`origin/main@bab1ca4b`，Windows 隔离 Web／Chrome、真实 DeepSeek；终端为独立 ConPTY）：真实安排45秒提醒，无新用户输入即 MAP_WAKE，原会话只触发一次。取消与跨到期停机恢复未重验。证据与原始记录留在本地 `.tools/verification/requirements-20261110114551-evidence/`；本轮没有修改产品代码。

- 时间较长，放在一轮验证的最后做。
- 倒计时文字是英文（`Waiting up to ...`），照原样匹配，不要找中文。
- 重启后的持久靠 sqlite + `OneShotClock.run` 的 `next_pending`，不是 `recovery.py`；`recovery.py` 只处理重启前「已开始但没结果」的 `schedule_once`/`cancel_schedule` 调用。
- 重启后仍可运行的长期 Agent 自动续跑；定时事实照常投递并触发处理，未知结果由模型核对，无需人工继续。
- 历史 live 状态：通过（2026-10-12，main@1a4790a），重启后持久性未测。2026-10-18 按源码改写，未重新 live 验证。

- 2026-10-20 维护实测（`origin/main@32860f6`，Windows Chrome/ConPTY，隔离 home）：UI 请求 45 秒 schedule_once，倒计时可见，无新用户输入即回复 WOKE_UP；重启持久性、取消与非法参数未重验。

- 2026-10-22 全量维护（`origin/main@4c000ca`，Windows Chrome/ConPTY，隔离 home、真实 DeepSeek）：真实 schedule_once 45 秒倒计时可见，无新用户输入即 MAP_WAKE；取消、重启持久化与错参未重验。
