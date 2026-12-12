# 计划、消息时间与上下文用量

子任务用 `update_plan` 维护本线计划，呈现见 [工作计划](work-plan.md)；消息尾部显示时间；输入框显示上下文用量，超过阈值自动 compact。来源：`konden/assistant/work_plan.py`、`WorkPlanPanel.tsx`、`messageTime.ts`、`ContextUsage.tsx`（私聊与三方输入区共用用量环）、`Conversation.tsx`（compact 失败提示）、`SelectedModelsPanel.tsx`（阈值字段）、`konden/assistant/compact/core.py`（`find_history`、`compact.window_rolled_over`、`latest_input_tokens`；`model_usage` 是 journal 的用量元数据键）。

需求依据：[上下文压缩](../../../../docs/架构/上下文/上下文压缩.md)、[用量与压缩](../../../../docs/架构/上下文/上下文投影.md#用量与压缩)、[Web：展示状态的来源](../../../../docs/架构/入口/Web.md#展示状态的来源)。切窗不丢事实、不重跑副作用，用量缺失保持未知。

## Sub-features

- `plan-panel`：见 [work-plan.md](./work-plan.md)。
- `message-time`：用户消息外侧与 Bot 回复后的过程栏显示消息时间；悬停可看完整日期时间。不再显示每轮耗时或运行秒数。
- `context-meter`：输入区右侧用量环，`role="img"`，`aria-label` 为 `<标题> · <已用> / <上限> tokens`。标题：有本窗口用量且有阈值时 `N% 已用`；本窗口还没有用量时 `暂无本窗口用量`；有用量但没有阈值时 `上下文用量`。token 数 ≥ 1000 写成 `64K` / `12.3K`，缺失写 `—`。
- `compact`：输入 tokens 达到模型的 `上下文整理阈值` 时整理上下文，之后模型可用 `find_history` 找回旧内容。
- `history-search`：`find_history` 将带时区的记录时间范围、消息序号范围与字面关键词组合筛选，命中项带 `occurred_at` 和原文引用；工具结果随发起它的助手消息组返回。

## How to get to it (user POV)

- 发 `请委派一个子任务，让它用 update_plan 列三步计划，再逐步完成并交回结果。`
- compact：在 `模型配置 → 已选模型` 打开 `<供应商> <模型> 更多设置`，改 `上下文整理阈值`（最小 1，新勾选模型默认 500000）。

## Driving it with the browser

- **计划**：生命周期（创建、标记、更新、回收、完成）的完整判据见 [work-plan.md](./work-plan.md)，本条不再重复。
- **消息时间**：(a) 用 `GET /api/sessions/<id>` 的事件时间对照。(b) 用户消息外侧和 Bot 过程栏右侧有时间。(c) 刷新后仍来自同一事件；不能再按旧版 `耗时` 文案或墙钟差判断。(d) 无时间的临时流式内容不应被当成已结束轮次。
- **上下文用量**：
  - (a) 发送一轮后 `GET /api/sessions/<id>` 的 `context_input_tokens` 与当前窗口最近一次模型输入用量一致；不是累计计数，不要求随轮次单调增加。
  - (b) 用量环 `aria-label` 为 `N% 已用 · <context_input_tokens 格式化> / <阈值格式化> tokens`，N = round(已用/阈值×100)。
  - (c) 换会话模型后上限随 `GET /api/sessions/<id>/model` 的 `effective`（缺失时 `selected`）的 `compact_threshold_tokens` 变化。
  - (d) 新会话还没有模型回复时 → `暂无本窗口用量 · — / <阈值> tokens`。
- **compact**：把当前模型的 `上下文整理阈值` 调到很小（如 2000），直接点 `保存配置`，连续发几轮长消息。
  - (a) `GET /api/sessions/<id>` 的 `compact_count` 递增，journal 中有 fact `compact.window_rolled_over`；`compact_phase` 可短暂经过 `running`、`ready`，完成后回到 `null`，不要求最终保持 `ready`。
  - (b) compact 成功没有任何提示；刚滚到新窗口时 `context_input_tokens` 为 `null`，用量环先显示 `暂无本窗口用量 · — / 2K tokens`，下一次回复后才有新窗口的数值；不保证新窗口的输入用量一定低于整理前。
  - (c) 之前的用户消息在界面上仍可见。
  - (d) compact 失败时 `compact_phase` 为 `failed`，输入区出现红色提示 `上下文整理失败。窗口仍超预算时会话无法继续推进。`。先修复失败原因并恢复会话，再问模型最初说过的暗号；成功整理后的模型应能经 `find_history` 找回。失败仍超预算时不能要求模型继续回答。
- **历史检索**：在同一 Bot 对话中发送两条含独特标记的记录，经过 compact 后，请 Bot 用 `find_history` 按日期和该标记查询，并以 `limit=1` 翻页，再用返回的引用调用 `read_content` 核对原文。
  - (a) 对照 `GET /api/sessions/<id>` 和本次工具结果：原消息仍在；命中项的时间对应其消息组最初记录时刻；原文引用能读取准确内容。
  - (b) 实际工具调用同时携带 `query`、带时区的 `start_time/end_time`；开始时刻包含，结束时刻不包含。查整日使用当地当天零点到次日零点。
  - (c) 续页沿用 `upto`、筛选条件和 `next_offset`；期间新到的消息及工具结果不改变原查询页。改变时间或关键词后，结果按新条件计算。
  - (d) 查询不含样本的时间范围应返回空结果；不带时区或起止颠倒应返回 `INVALID_ARGUMENT`。外置正文仍沿引用读取，不把未命中解释成历史已被删除。
  - (e) 另测自然语言回忆，提问不提供工具名、精确时间或独特标记：如“九月份那个日志传不上去的事”“之前那个发一条却收到两条的事”“上个月聊过哪些问题”。样本应包含不同月份、早期方案和后续修正；先确认当前模型上下文没有答案，再对照实际检索结果与最终答复。构造历史与人工设置摘要的验收，要与真实 compact 验收分别记录；不能把少量样本通过视为数千轮历史的检索效果。

- **切窗期间与恢复**：后台命令、子协作尚在进行时触发 compact，并在交接期间发送新消息；切窗后新事实保留，原命令不重跑，子身份不重建。后台交接只读，失败不能自动重试或发布半成品；已接纳发布中断后接续原发布。用现有 compact／进程用例准备确定时序，实际触发情况与页面观察分别记录，未注入的边界不计通过。

## Gotchas

- 2026-11-10 需求对齐（`origin/main@bab1ca4b`，Windows 隔离 Web／Chrome、真实 DeepSeek；终端为独立 ConPTY）：消息时间和本窗口用量环与 GET 对照。真实 compact 及交接期间事实与身份保持未重验；耗时口径冲突单列。证据与原始记录留在本地 `.tools/verification/requirements-20261110114551-evidence/`；本轮没有修改产品代码。

- 改 `上下文整理阈值` 会写 `config.json`，验证结束要改回或丢弃临时 home。
- 阈值字段不接受 0、负数和小数；表单校验见 model-settings。
- 没有「compact 成功」提示，判据只能看 `compact_count`、`compact_phase` 和 journal fact。
- 历史验证：2026-10-12（main@1a4790a）只经 API 核对通过，UI 未验。2026-10-18 按源码改写耗时、用量环与 compact 判据，未 live 复跑。

- 2026-10-20 维护实测（`origin/main@32860f6`，Windows Chrome/ConPTY，隔离 home）：真实回合的上下文用量与耗时可见，API context_input_tokens 有值；compact 阶段和计数未触发，不能据此标为通过。

- 2026-10-22 全量维护（`origin/main@4c000ca`，Windows Chrome/ConPTY，隔离 home、真实 DeepSeek）：真实回合时间与上下文用量环、200K 阈值和 GET 一致，不再有轮次耗时；compact 未触发。

- 2026-10-27 历史检索增量（Windows Chrome、隔离 home、真实 DeepSeek Flash）：同一 Bot 经三次 compact 后，按带时区时间范围和关键词以每页一条找回两条旧记录，沿同一截止位置续页并逐条回读原文通过；结果时间与原消息一致。未来日期范围返回空结果、无时区输入返回 `INVALID_ARGUMENT`。证据保留在任务 worktree 的 `.tools/history-verify-evidence/`；未验证数月真实历史的检索效果及 Linux 页面。

- 同日补测自然语言回忆（同环境、构造跨月记录、逐项设置不含答案的当前摘要）：上述三类提问均找回最终结论，并识别已撤回的初步方案。“上个月”样本自行选择九月起止时间并回读原文；“九月份那个……”样本使用关键词查询后按记录时间辨别，未调用时间筛选。证据在 `.tools/history-fuzzy-verify-evidence/`；这三条样本不代表数千轮或真实跨月使用的检索效果。
