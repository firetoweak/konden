# Konden SimLab · 自主性虚拟验证台

用于把多天跨度的 Konden 自主性行为实验压缩到分钟级，支持反复回放、A/B 对照和交互单步调试。

## 设计原则

- **Konden 不知道自己在实验里**：直接运行真实 `open_main_session`、真实 `spawn` Worker、真实 `OneShotClock` / `RoutineClock` / `EventIngress` 和真实 stdio MCP 服务。
- **跨进程统一业务时钟**：通过 [konden/runtime/clock.py](../../konden/runtime/clock.py) 的 `KONDEN_SIM_CLOCK_FILE` 环境变量同步 Host、所有 Worker/Fork 子进程以及外部虚拟世界 MCP 服务的业务时间；进程超时、锁自旋和 DB 租约保持真实单调时钟。
- **离散事件跳转（Advance-to-Next-Event）**：等待全员安静（`main`、所有 `fork`、后台命令与 `inbox` 均空闲）后，直接将虚拟时钟跳到“剧本事件 / Konden 闹钟与例行任务 / 合成触发器”中的最近时间点；静默世界变化不唤醒模型。
- **单一事实源评测**：所有因果时间线、唤醒来源和取证结果直接从 Konden 真实 Journal、`automation.sqlite`、`routines.sqlite` 与 `world.sqlite` 提取。

## 常用命令

列出全部内置场景（含讨论稿中的 CI 变体 A/B/C/D、开放对照组和邮件静默回查）：

```powershell
.\konden-env\Scripts\python.exe -m scripts.simlab list
```

离线零成本端到端试跑（跑真实 Konden 进程 + 真实 MCP，仅使用内置脚本模型，约 10～20 秒完成全部场景并生成 `report.html`）：

```powershell
.\konden-env\Scripts\python.exe -m scripts.simlab run ci_variant_a ci_variant_b ci_variant_c ci_variant_d mail_silent_vs_push
```

使用本机真实模型（复用 `~/.konden` 连接配置）并附带固定周期轮询基线对照：

```powershell
.\konden-env\Scripts\python.exe -m scripts.simlab run ci_variant_a ci_variant_b ci_variant_c ci_variant_d --live --label v1 --compare-fixed-poll 2h
```

单步交互控制台（支持实时 `step 2h` / `next` / `user` / `action` / `publish` / `override` / `reset`）：

```powershell
.\konden-env\Scripts\python.exe -m scripts.simlab interactive ci_variant_b --live
```

从真实 Konden 会话冻结基准快照并分叉：

```powershell
.\konden-env\Scripts\python.exe -m scripts.simlab snapshot create --home <源home> --workspace <源workspace> --out .tools/snapshots/baseline
.\konden-env\Scripts\python.exe -m scripts.simlab run ci_variant_a --live --snapshot .tools/snapshots/baseline
```

## 自定义 JSON 场景

可以直接传任意 `.json` 场景路径给 `run` 或 `interactive`，支持：

- `seed_history`：T0 之前的历史对话线索
- `initial_world_actions` / `timeline`：按偏移量安排静默世界变化（`world_action`）、主动事件推送（`push_event`）、定时用户插话（`user_message`）和工具故障覆盖（`override_set` / `override_clear`）
- `behavior_triggers`：按工具调用动态派发后续外部反馈
- `reactive_user_rules`：根据 Agent 发出的可见消息按延迟触发模拟用户回应
- `synthetic_trigger`：可选的实验主动入口（`fixed_poll` / `idle_pulse`），独立标记来源
- `probe_question`：在冻结追问前证据后发出的隐藏后测问题
