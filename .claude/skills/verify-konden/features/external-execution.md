# 外部执行

先核对隔离实例已登记并启用的执行器，见 `konden/external_execution/registry.py`。真实派单需要对应程序及独立授权。测试审批交错时可在隔离 home 的 `state/external_agents.json` 登记本地替身，命令为项目 Python 和 `tests/fixtures/acp_agent.py` 的绝对路径，明确标记为模拟。

在「设置」→「能力与扩展」→「外部助手」找到已登记的本地替身。点「测试连接」核对 `fixture`，再「设为默认」并「停用」。对照 `GET /api/external/agents`，检查该项的默认标识已清除。重新「启用」后再派单，连接成功只证明握手完成。

在同一页签将替身的默认模型从 Basic 切为 Plus，确认推理强度新增 Deep，选中并保存。重新打开核对配置。选「沿用助手默认值」后取消，核对原配置仍在。真实助手按各自返回选项核对模型、推理强度、权限和快速模式，不预设数量。确认未启用的助手不会自动启动。

请主线委派任务文本 `PERMISSION`，将两项请求都转给人。点页头执行器图标核对「等你确认」，在「待确认操作」逐项展开「查看操作参数」。两项都指向 `result.txt`，依次点「拒绝一次」，检查 `approvals` 由两项减为一项再清空，工作目录的 `decision-int.json` 与 `decision-str.json` 分别记录 `reject_once`。另验真实执行器的任务结果。

再让主线和内我各委派一个分身发起同样的本机模拟任务。检查分身实际看到的权限选项只能允许一次或拒绝一次，不能转给人。核对 `approvals` 为空。分身拒绝并汇报后，若需人决定下一步，只能由主线来问。用 `test_parent_stop_expires_child_permissions_without_user_cards_or_restart` 检查越权请求被拒绝，叫停后未处理的请求失效。
