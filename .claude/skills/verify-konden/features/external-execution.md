# 外部执行

先核对隔离实例已登记并启用的执行器，见 `konden/external_execution/registry.py`。真实派单需要对应程序及独立授权。测试审批交错时可在隔离 home 的 `state/external_agents.json` 登记本地替身，命令为项目 Python 和 `tests/fixtures/acp_agent.py` 的绝对路径，明确标记为模拟。

在「设置」→「能力与扩展」→「外部助手」找到已登记的本地替身。点「测试连接」核对 `fixture`，再「设为默认」并「停用」。对照 `GET /api/external/agents`，检查该项的默认标识已清除。重新「启用」后再派单，连接成功只证明握手完成。

请主线委派任务文本 `PERMISSION`，将两项请求都转给人。点页头执行器图标核对「等你确认」，在「待确认操作」逐项展开「查看操作参数」。两项都指向 `result.txt`，依次点「拒绝一次」，检查 `approvals` 由两项减为一项再清空，工作目录的 `decision-int.json` 与 `decision-str.json` 分别记录 `reject_once`。另验真实执行器的任务结果。
