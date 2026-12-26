# 定时唤醒

请主线实际登记一项带唯一标记、不会在测试期间到期的提醒。打开「设置」→「节律与计划」→「一次性提醒」，对照 `GET /api/plans` 的 `reminders` 核对内容和本地时间。点「取消提醒」并确认，刷新后核对该项消失。议程文字不能证明已登记。到期投递另验，跨重启核对原话题只收到一次，已取消项不再触发，见 `tests/assistant/test_session_reminders.py`。

用上述文件的 `test_only_natural_rest_allows_a_child_reminder_to_wake_it` 对照分身自然休息和被叫停两条路径。核对提醒登记在分身自己的会话，到期只唤醒自然休息的分身。对照主线的提醒列表，确认没有混入该项。分身主动建议是否展示给用户仍待讨论，见 [#468](https://github.com/firetoweak/konden/issues/468)。

在空白隔离 home 打开「设置」→「长期记忆」→「经历回顾」。对照 `GET /api/memory` 的 `last_wake` 与 `next_check`。首次启动安排两小时后检查，尚无运行记录。已有排期时重启，核对时间不变。主线的提醒列表不含内我的排期。

用 `tests/assistant/test_dream.py` 控制到期和重启。无新增经历时不调用模型，按原间隔顺延，最长三小时。新增一条用户消息后，到期时核对内我收到带新增经历目录的 `automation.time_reached`。内我休眠时若未留下排期，系统补排三小时后检查。区分系统安排与内我实际发出的 `schedule_once`，见[内我与回顾](../../../../docs/架构/多智能体/内我与回顾.md)。
