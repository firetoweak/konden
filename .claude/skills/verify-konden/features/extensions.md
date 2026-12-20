# 扩展能力：MCP、Skill、CLI

先完成一次对话。从「设置」进入「能力与扩展」，按「内置」「MCP」「Skill」「CLI」查看主线最近观察到的目录。用「查找能力」搜索，再换分类核对筛选清空。目录只供查看，空列表与尚未读取分开记录。刷新不会主动扫描登记。

登记申请在输入框上方的「待确认操作」，见 `web/src/Interactions.tsx`。请助手提交登记本机已有 CLI 的申请。展开「扩展操作」核对摘要、来源和风险。发普通消息不能批准。点「拒绝」后原卡消失且隔离 home 的 clis/registry.json 无新登记。批准分支只在受控验证项目中点「批准并执行」，核对目标只登记一次。

MCP 安装或更新只在对话中提供公开配置。展开「扩展操作」核对命令和参数或目标网址，再展开「填写连接凭据（可选）」。用隔离测试服务和虚构标记，禁止使用真实凭据。

- stdio 可用项目 Python 启动 `tests/fixtures/mcp_stdio_server.py`。只在审批卡填写环境变量 `MCP_TEST_TOKEN`，批准后加载该组并调用 `read_test_token`。在轨迹里核对工具结果中的值为 `***`，后续模型输入与对话快照里没有标记。若先后批准两个同 ID 的安装，后一个不能覆盖已有服务。回查原服务仍能调用。
- 用 `https://example.invalid/mcp` 仅测试拒绝。窄屏打开表单，核对 Bearer 令牌、查询参数和请求头入口。填入虚构值，点「拒绝」，确认决定请求不含凭据，未连接该目标。

GET /api/conversation 的 controls 为扩展请求，决定指向 /api/control/decision。外部执行器的 approvals 使用 /api/external/decision，选项由具体请求提供。两者均按原会话和请求身份确认。
