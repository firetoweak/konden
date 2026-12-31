# 判断和整理交接期间的模型选择

源码同步提交：`012e7626d6130df30f2e9dd5598c7d8e768821fc`，`in sync`。从 `6b29ce94` 核对到本次桌面工作区变更。主线仍在判断开始时取模型与推理档位，同轮纠偏沿用该选择。整理读取者仍从交接请求恢复配置。

## 范围与对应

- `Save` 表示全局配置由 A 切换到 B，后续读取可见新值。A、B 各代表一套模型与推理档位，整理交接还包含阈值。允许保存时从候选中移除 A。
- [JournalBackedLlmDecisionMaker.decide](../../konden/assistant/decision.py) 进入判断时读取一次配置，对应 `Decide`。第二次 `Decide` 取代上轮，表示开始下一次判断。`Correct` 对应同一调用内的第二次尝试。分别由 `CurrentAtStart` 和 `SameCorrection` 对照进入判断时的配置。
- [CompactBoundary.snapshot](../../konden/assistant/compact/core.py) 读取配置并把值随交接请求保存。`Snapshot` 取读取时刻，之后写入请求沿用局部值。`ReadHandoff` 对应[组装读取者](../../konden/assistant/assembly.py)时从请求恢复配置。`SameHandoff` 要求读取者使用交接时的选择。
- `atDecision`、`atSnapshot` 仅记录核对基准。最多两轮判断，每轮一次纠偏，一次保存、一次交接和一次读取。只检查选择一致性，不假定公平性，不检查连接可用性、配置写入失败、供应商结果或整理质量。

桌面工作区操作由主线直接决定，沿用该次决策的模型。旧配置迁移与工具可用性分别由[初始化回归](../../tests/assistant/test_initialize.py)和[工作面板回归](../../tests/assistant/test_panel.py)核对，不在本模型的有限范围内。

## 复核

`python scripts/ci.py formal --model 12` 与 `$statechart` 通过，60 个不同状态，112 条边。

| 破坏 | 最短反例 | 隔离源码回归 |
|---|---|---|
| 一直取 A | 保存 B → 开始判断，违反 `CurrentAtStart` | [模型设置](../../tests/channels/test_model_settings_web.py) 缓存第一次配置后，下一轮仍用 A |
| 纠偏重读当前设置 | 开始判断 → 保存 B → 纠偏，违反 `SameCorrection` | 同一用例把读取放回循环后，第二次调用提前使用 B |
| 读取者忽略交接配置 | 生成交接 → 保存 B → 读取，违反 `SameHandoff` | [交接回归](../../tests/assistant/test_compact.py) 检出读取者改用了 B |

三处源码还原后回归通过。若不再支持运行中切换，或判断与交接不再跨越配置更新时删除失效部分。
