# MCP 连接所有权、失效与清理

源码同步提交：`64cdb073eb4cbe7c3fc626493d27a04d0848b359`，`in sync`。从 `1b3da6c3` 核对 `9d60e0ae` 和 `64cdb073`。[连接管理器](../../konden/mcp/client_manager.py) 扩展了返回文本中的凭据遮盖，连接取得、失效、关闭与错误传播未变。审批输入和注册表更新由[审批](../../tests/mcp/test_approval.py)与[登记回归](../../tests/mcp/test_mcp.py)单独覆盖。

## 范围与对应

`Open` 创建物理连接和 owner，`Started` 收到就绪回执。`Adopt` 对应 `_ensure_connection` 取得锁后检查关闭标志、代次和现有缓存，迟到的连接进入清理。`Invalidate` 增加代次并移除缓存，`CloseManager` 清空缓存。`Call` 表示取得连接。`StartFailed` 和 `Cleanup` 对应 `_SdkConnectionOwner` 保留启动与清理错误。

一个服务、两个物理句柄、最多两次失败和一次失效，无公平性假设。`OwnerStartsOnce` 限制每个物理句柄的所有者数和已发布句柄数。打开在锁外进行，两个候选可以并存，所以配置不检查更强的 `OneOwnerPerServer`。`CloseIsFinal`、`NoReuseAfterInvalidate`、`FailuresBothReported` 检查关闭、代次和错误传播。已借出的请求、传输超时及远端副作用在范围外。

## 复核

`python scripts/ci.py formal --model 9` 与 `$statechart` 检查通过，1,000 个不同状态。正例超过 500 状态绘图上限。

让 `Cleanup` 在启动失败时只保留首个错误，命中 `FailuresBothReported`。隔离源码让 owner 丢弃关闭错误，[生命周期回归](../../tests/mcp/test_lifecycle_errors.py) 检出缺失的 `close TLS`，还原后通过。

SDK 接管完整生命周期且已有验证覆盖并发取得、失效、关闭和双错误传播时删除。
