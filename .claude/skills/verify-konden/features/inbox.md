# 待你过目与静默缓冲

右上角「待你过目」承接主线通过 `ask_user(in_inbox=true, title=...)` 留下的后台发现、提议或非紧急确认。

- 让主线发一条 `in_inbox=true` 且带 `title` 与选项的待看项，同时发一条普通聊天回复。核对未回复前该条目不进入聊天消息流、底部不弹问题卡片，仅右上角「待你过目（1）」角标可见；对照组 `in_inbox=false` 仍在聊天流中展示。
- 点开「待你过目」，核对标题、时间、正文、可选时限说明、选项与自由回复框，且不存在静默「忽略」按钮。
- 点选一个选项或输入自由回复，核对请求走 `POST /api/answer`、条目出桶，聊天流以引用原待看条目的形式开启独立新主题，主线收到答复并可继续回复（支持展开全文查看长引用）。见 `konden/assistant/clarification.py`、`konden/assistant/attention.py`、`web/src/Interactions.tsx`。

需要人批准的操作在输入框上方的「待确认操作」，见[扩展操作](extensions.md)和[外部执行](external-execution.md)。

Host 内部的静默缓冲队列（`PendingInboxStore` + `WakeGate`）不再对前端暴露，也没有忽略接口。留有草稿或一直聊天时，普通分身来信与外部事件最多等待 10 分钟，到期送达但不打断正在进行的判断；停止输入、主线空闲且静默期结束后自动放行。分身来信按原身份逐条交付，普通外部事件可合批。见 `tests/assistant/test_inbox.py`。
