# 外部事件订阅

Bot 通过 `subscribe_events`、`list_subscriptions`、`unsubscribe_events` 关注外部变化。系统发现变化后投递到该 Bot 主线，由主线判断是否处理或通知人。源码入口为 `konden/events/`、`host/supervisor.py` 和上下文投影；页面实时推送另见 [realtime-events](realtime-events.md)。

需求依据：[运行语义规约](../../../../docs/架构/运行语义规约.md#五条约束)、[自动化边界](../../../../docs/架构/运行/自动化.md)、[#339 最新路由决定](https://github.com/firetoweak/konden/issues/339#issuecomment-7404766094)。当前为实验实现，未覆盖的目标和实现分歧须单独记录。

## Sub-features

- `sources`：`github` 支持仓库 PR 的 opened、pushed、checks_finished、conflicting、merged、closed，可按 PR 号与 kinds 收窄；需后端可用的 `gh` 及仓库访问权限。`git` 支持已挂载项目本地分支的 branch_updated。
- `subscribe`：订阅带关注理由，首次采样建立起点，不补送此前变化。列出只显示本工作线登记的订阅及来源读取错误；取消也只作用于本工作线。
- `delivery`：同一事件在每个目标 Bot 内只投主线一次，保留匹配订阅及其理由。子任务可登记订阅，结束后不再匹配新事件。
- `recovery`：已形成的待投递内容沿原身份补投；全部投递完成后才推进来源快照。不能由此声称停机期间所有短暂外部状态都能补齐。
- `boundary`：事件标题和提交说明是外部资料，不产生人的授权。当前没有 Web 订阅管理、邮件或 IM 适配器。

## How to get to it (user POV)

启动隔离实例并通过模型测试。为 Bot 挂载隔离 Git 项目，确认分支名。通过消息要求 Bot 登记并列出订阅，不创建例行任务来发现变化。GitHub 路径另需可访问的测试仓库与可控远端事件。

## Driving it with the browser

- 让 Bot 订阅隔离项目的指定本地分支，理由为本轮核验。等待首次采样完成后，在人的隔离检出中提交唯一说明。不要再发消息；观察主线收到变化并显式报告。核对会话中的 `event.received`、提交号、关注理由及投递身份；无变化的下一轮采样不新增同一事件。
- 取消订阅后再次提交，确认没有第二条投递。错误项目应返回明确原因；来源读取失败应能从 `list_subscriptions` 看到，恢复环境后继续采样。
- 主线与子任务重叠订阅同一事件，只应给该 Bot 主线一份。子任务结束后不再匹配新事件。重启投递测试分别覆盖写入前失败和接纳后丢确认，检查原身份只接纳一次；源码测试不能替代真实 Host 取证。
- GitHub 验证使用真实可控 PR 和 CI；记录延迟与来源权限。未触发真实远端事件时明确未验证，不把本地 Git 通过视作 GitHub 通过。

## Gotchas

- 当前实现仍按分支归属自动纳入 Bot，并过滤该 Bot 的 opened/pushed，与 #339 最新决定不符。保留目标预期，作为产品差异报告，不能据现有测试改写验收预期。
- 本地 Git 路径只观察本地 refs，不会主动 fetch 远端。首轮采样失败时尚未建立起点，恢复后的第一份快照也不会补发此前变化。

2026-12-08，`b26ddb98`：真实本地 master 提交触发一次主线报告；后续采样没有重复，取消后再次提交没有新事件。事件事实共一条，订阅列表为空。证据在本地 `.tools/maintain-verification/20261208/evidence/external-events/`。真实 GitHub 事件、停机期间短暂状态与投递中断未在本轮验证。
