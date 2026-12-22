# 插话后的单一决策链

源码同步提交：`67615b20565c971478ea1ad8080c5c0a5eed27fd`，`updated`。[02](../02-DecisionCancellation/README.md) 只看输入，[04](../04-ToolPairing/README.md) 只看一组调用，都表达不了插话后新旧两组结果交错。实际缺陷正出在这里：旧结果和新工作各自续步，后一步看不到前一步刚发出的工作的结果。

## 范围与对应

- [StateProjector](../../konden/runtime/state.py) 的 `_requires_decision` 决定一条结果是否单独续步，对应 `Continues(i)`：没有未处理的输入，没有判断看过它，也没有更新的判断仍在等自己的结果。
- `Freeze` 取得当时已有的全部结果，`Commit` 提交判断并可再发出一件工作，对应 [StepRunner](../../konden/runtime/step.py) 冻结和提交的观察位置。`Interject` 代表用户发言或紧急事实，不等在途工作，并撤回尚未提交的判断。`Arrive` 允许结果以任意次序到达。
- `ContinuesFromLatestWork`：由结果引起的判断必须已看到最近一次发出的工作的结果。`ContinuesOnlyWithNews`：这类判断至少带来一条没看过的结果。`EveryResultIsSeen`：每条结果最终都被某次判断看到。

至多四件工作、三次输入，每步至多一件工作。最终性质假定判断和结果到达弱公平，即工作总会有终局。同一步的多个调用见 04，休息、叫停、续步取消、失联恢复和非紧急事实的排队未建模，由下列回归覆盖或仍属各自模型。

## 复核

`python scripts/ci.py formal --model 11` 与 `$statechart` 检查通过，2,672 个不同状态，超过 500 状态绘图上限。缩小到两件工作、两次输入时为 83 个状态，三条性质同样成立。

| 破坏 | 模型命中 | 隔离源码中的[批次回归](../../tests/runtime/test_user_input_batch.py) |
|---|---|---|
| 不等更新的工作 | `ContinuesFromLatestWork`，最短 8 步 | 插话后分成两条、慢结果插队 |
| 不管结果是否看过 | `ContinuesOnlyWithNews` | 一起看到的结果重复唤醒 |
| 有过更新的工作就不再续步 | `EveryResultIsSeen` | 新工作结束后才到的结果丢失 |

不再允许输入越过在途工作，或同一模型已覆盖多组调用与输入交错时删除。
