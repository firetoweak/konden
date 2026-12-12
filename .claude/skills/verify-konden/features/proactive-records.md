# 职责与议程

人在 Bot 资料中查看和纠正职责与议程。主线可直接读取和更新这两份记录，子任务按需加载 `builtin:proactive` 后操作同一份记录。入口与状态来自 `ProactivePanel.tsx`、`konden/assistant/proactive_tools.py`、`proactive_records.py` 和 `konden/channels/web/channel.py`。

需求依据：[记忆的适用范围](../../../../docs/架构/上下文/记忆.md#适用范围与维护)、[运行语义规约](../../../../docs/架构/运行语义规约.md#五条约束)。职责认知不扩大授权；保存成功不等于模型已经读取或采用纠正。

## Sub-features

- `edit`：分别编辑、保存、清空职责与议程，可撤销未保存内容。切换页签保留各自草稿，切换 Bot 不串草稿。
- `notify`：人的保存把本次纠正原文留在会话，并通知 Bot 读取最新记录。正文后续仍可变化，不能用旧通知恢复当前正文。
- `conflict`：他人先保存时保留本地草稿，显示当前版本并要求核对；可「已核对，继续编辑」或「使用最新正文」。
- `schedule`：议程文字不创建或修改时间安排。提醒在「例行任务」中管理，知识笔记目录在页签底部显示。

## How to get to it (user POV)

Web 已连接，打开一位未删除 Bot，点「显示 Bot 资料」→「职责与议程」→「职责」或「议程」。无需代码项目；验证模型是否采用纠正还需可用模型。

## Driving it with the browser

- 在职责正文保存一句范围明确的纠正。核对「已保存并通知 Bot 读取最新记录。」、会话中的用户纠正原文，以及 `GET /api/agents/<id>/proactive` 的 `role.content`。让 Bot 读取当前职责并复述，检查实际工具调用，不能只凭保存提示判通过。
- 另存议程，重开资料并刷新。GET 的 `role` 与 `agenda` 各有自己的 `path/version/content`，修改议程不覆盖职责；核对例行任务的时间安排未变。重启后正文仍在。
- 两个页面同时编辑同一 Bot 的职责，先保存一侧；另一侧保留草稿，提示核对并禁止直接覆盖。使用最新正文后能继续编辑。失效连接不能保存。

## Gotchas

2026-12-08，`b26ddb98`，隔离 Windows Web、Chrome 与真实 GPT-6.2-Sol：页面保存职责纠正、GET、会话留痕及 Bot 实际读取并确认范围通过。议程编辑、版本冲突和跨平台未在本轮重验。证据在本地 `.tools/maintain-verification/20261208/evidence/proactive-records/`。
