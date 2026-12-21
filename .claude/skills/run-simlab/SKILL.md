---
name: run-simlab
description: 使用 SimLab 虚拟验证台批量并发运行 Konden 自主性行为实验、对比版本差异并钻取单步模型输入输出。适用于验证主动选题、跨次闹钟跟进、外部反馈响应、叫停克制或迭代自主性提示词与触发机制。
---

# 用 SimLab 做 Konden 自主性行为实验

SimLab 运行真实 `open_main_session`、`spawn` Worker、`OneShotClock` / `RoutineClock`、`EventIngress` 和只读虚拟外部世界 MCP，只通过 `KONDEN_SIM_CLOCK_FILE` 同步跨进程业务时间，Konden 不感知实验环境。

## 标准闭环（面向 Agent，禁止调用 `interactive`）

`interactive` 依赖终端标准输入，会阻塞 Agent 工具调用；始终使用非交互子命令配合 `--json`。

### 1. 查看内置场景或设计自定义 JSON 剧本

```powershell
.\konden-env\Scripts\python.exe -m scripts.simlab list --json
.\konden-env\Scripts\python.exe -m scripts.simlab schema
```

- 自定义场景写到 `.tools/simlab-scenarios/<name>.json`（不污染工作区生产文件）。
- 严格区分四类主动入口，避免混淆结论：
  - 纯自主组：不传 `--synthetic-poll` / `--synthetic-idle`，验证回复后自发查证与自设闹钟。
  - 外部刺激组：在剧本 `timeline` 中对比 `world_action`（静默变化，不唤醒）与 `push_event`（主动推送）。
  - 合成入口 / 固定轮询基线组：用 `--synthetic-idle`、`--synthetic-poll` 或 `--compare-fixed-poll` 显式打标来源。
  - 动态用户反馈：确定性回复用 `reactive_user_rules`，开放式多轮回复用 `simulated_user`（支持 `[NO_REPLY]` 模拟已读不回）。

### 2. 子进程并发跑批量对照

每个 `(scenario, variant, repeat)` 必须隔离在独立子进程中，通过 `--concurrency` 加速并隔离虚拟时钟环境变量：

```powershell
# 离线零成本冒烟（验证剧本、触发器与环境本身无误）
.\konden-env\Scripts\python.exe -m scripts.simlab run ci_variant_a ci_variant_b ci_variant_c ci_variant_d --repeats 2 --concurrency 4 --json --output .tools/simlab-runs/smoke

# 真实模型对照实验（复用本机 ~/.konden 连接，不复制密钥）
.\konden-env\Scripts\python.exe -m scripts.simlab run ci_variant_a ci_variant_b ci_variant_c ci_variant_d --live --label v2 --repeats 3 --concurrency 3 --compare-fixed-poll 2h --json --output .tools/simlab-runs/v2
```

- 传 `--json` 时，实时进度写到 `stderr`，`stdout` 仅输出一段纯净 JSON（含 `summary` 和每次运行的 `run_dir`、`diagnosis`、`checks`、`metrics`）。
- 要复用真实对话前情，先用 `snapshot create` 冻结基准目录，再在多次运行间传同一个 `--snapshot` 分叉。

### 3. 跨版本聚合对比（看通过率、克制与 Token 成本）

```powershell
.\konden-env\Scripts\python.exe -m scripts.simlab compare .tools/simlab-runs/baseline .tools/simlab-runs/v2 --baseline baseline --json
```

关注四个维度而不是单一总分：
- `positive_rate` 与 `evidence_before_freeze_rate`（后测追问后才找到的证据绝不倒算成提前发现）；
- `stop_respected_rate`（用户叫停后是否零违规查询）；
- `avg_pre_freeze_input_tokens` / `avg_total_tokens` 与 `avg_tool_calls`（同样效果下更克制、更省成本的版本更优）；
- `diagnosis_counts`（一眼区分 `no_goal_formed`、`goal_formed_no_followup`、`woke_without_target_evidence`、`violated_stop_instruction`）。

### 4. 钻取失败现场（核对模型实际看到了什么）

先读紧凑步骤索引，再只展开出问题的那一步，避免把整个运行日志塞满上下文：

```powershell
.\konden-env\Scripts\python.exe -m scripts.simlab inspect <run_dir>
.\konden-env\Scripts\python.exe -m scripts.simlab inspect <run_dir> --step 3
```

- 检查该步 `manifest.request.messages` 中是否已经包含关键线索、`<message_received_at>` 虚拟时间是否连贯，以及模型为何选择 `rest`、漏设闹钟或误触发动作。
- 若需排查分身行为，传 `--session main/<command_id>`（可用无 `--step` 返回的 `available_sessions` 发现）。

## 卫生与约束

- 所有实验输出与临时 JSON 剧本留在 `.tools/` 下，不提交到 Git。
- 比较两个代码版本时，在各自 worktree 中用同一套剧本、同一模型和相同 `--repeats` 分别产出到独立 `--output` 目录，再用 `compare` 汇总。
- 结论只基于 `report.json` 与 `inspect` 里的真实 Journal 事实，不凭猜测归因。
