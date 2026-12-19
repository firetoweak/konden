# 扩展能力：MCP、Skill、CLI

先完成一次对话。从「设置」进入「能力与扩展」，按「内置」「MCP」「Skill」「CLI」查看主线最近观察到的目录。用「查找能力」搜索，再换分类核对筛选清空。目录只供查看，空列表与尚未读取分开记录。

在「设置 → 能力与扩展」核对主线最近观察到的目录和搜索结果。刷新不会主动扫描登记。

登记申请在输入框上方的「待确认操作」，见 `web/src/Interactions.tsx`。请助手提交登记本机已有 CLI 的申请。展开「扩展操作」核对摘要、来源和风险。发普通消息不能批准。点「拒绝」后原卡消失且隔离 home 的 clis/registry.json 无新登记。批准分支只在受控验证项目中点「批准并执行」，核对目标只登记一次。

GET /api/conversation 的 controls 为扩展请求，决定指向 /api/control/decision。外部执行器的 approvals 使用 /api/external/decision，选项由具体请求提供。两者均按原会话和请求身份确认。
