# 定时唤醒

请主线实际登记一项带唯一标记、不会在测试期间到期的提醒。打开「设置」→「节律与计划」→「一次性提醒」，对照 `GET /api/plans` 的 `reminders` 核对内容和本地时间。点「取消提醒」并确认，刷新后核对该项消失。议程文字不能证明已登记。到期投递另验，跨重启核对原话题只收到一次，已取消项不再触发，见 `tests/assistant/test_session_reminders.py`。

用独立实例核对 self：无待触发计划时启动收到一次 `dream.start`，有计划时重启不重复唤醒。无新增经历时到点不调用模型，同一提醒按原间隔顺延；增加一条用户消息后下次到点仅 self 收到 `automation.time_reached`，可自行安排下一次或取消。对照 `tests/assistant/test_dream.py`，不要用主线计划列表判断 self 是否有提醒。
