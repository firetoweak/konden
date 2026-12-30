# Konden SimLab · 自主性虚拟验证台

面向 Agent 自动化实验与人类复查的 Konden 自主性验证台：把多天跨度的行为实验压缩到秒～分钟级，支持子进程并发批跑、跨版本聚合对比、单步模型上下文钻取和快照分叉。

Agent 使用规范见 [run-simlab Skill](../../.claude/skills/run-simlab/SKILL.md)。

## 设计原则

- **Konden 不知道自己在实验里**：直接运行真实 `open_main_session`、真实 `spawn` Worker、真实 `OneShotClock` / `RoutineClock` / `EventIngress` 和真实 stdio MCP 服务（`mcp:project_services`）。
- **跨进程统一业务时钟**：通过 [konden/runtime/clock.py](../../konden/runtime/clock.py) 的 `KONDEN_SIM_CLOCK_FILE` 同步 Host、所有 Worker/Fork 子进程与外部虚拟世界 MCP 服务的业务时间；进程超时、锁自旋和 DB 租约保持真实单调时钟。
- **离散事件跳转与子进程并发**。等主线、内我、两边的分身、后台命令和收件箱都空闲后，按所有会话的提醒、例行任务和场景事件中最早的时间跳转。内我没有新经历时，记录顺延，不消耗唤醒预算。每次并发实验用独立子进程隔离环境变量和虚拟时钟。
- **单一事实源评测**：时间线、Token 成本、唤醒来源、取证判定与单步模型输入均直接提取自 Konden 真实 Journal、`model_manifest`、`automation.sqlite`、`routines.sqlite` 与 `world.sqlite`。

## 怎样核对跨会话跟进

从 `available_sessions` 取得完整地址，在同一轮实验里对照用户请求、委派、到点执行、汇报与主线交付。`wake_source` 随每条会话自己的输入更新，`first_proactive_phase` 取各会话中最早符合场景条件的动作。`trigger_counts` 包含会话来信等内部事件，和推进场景用的唤醒预算分开统计。

`schedules_created` 和 `schedules_fired` 不计内我自身的定时回顾。只靠正常回顾启动的工作，即便已经交付，按自设提醒评估也可能得到 `goal_formed_no_followup`。此时应对照回顾、分身实际操作和主线发给用户的结果判断。

## 常用命令

```powershell
# 列出内置场景 / 导出自定义 JSON 场景规范
.\konden-env\Scripts\python.exe -m scripts.simlab list --json
.\konden-env\Scripts\python.exe -m scripts.simlab schema

# 子进程并发批跑（离线零成本冒烟，stdout 纯净 JSON）
.\konden-env\Scripts\python.exe -m scripts.simlab run ci_variant_a ci_variant_b ci_variant_c ci_variant_d --repeats 2 --concurrency 4 --json

# 真实模型对照（复用 ~/.konden 配置）+ 2h 固定轮询基线
.\konden-env\Scripts\python.exe -m scripts.simlab run ci_variant_a ci_variant_b ci_variant_c ci_variant_d --live --label v1 --repeats 3 --concurrency 3 --compare-fixed-poll 2h --json --output .tools/simlab-runs/v1

# 跨目录/跨版本聚合对比（通过率、克制、Token 成本差值）
.\konden-env\Scripts\python.exe -m scripts.simlab compare .tools/simlab-runs/v1 .tools/simlab-runs/v2 --baseline v1 --json

# 钻取单次运行的步骤索引或指定步骤的完整模型输入/输出
.\konden-env\Scripts\python.exe -m scripts.simlab inspect <run_dir>
.\konden-env\Scripts\python.exe -m scripts.simlab inspect <run_dir> --step 2
.\konden-env\Scripts\python.exe -m scripts.simlab inspect <run_dir> --session self
# 从 available_sessions 取分身的完整地址
.\konden-env\Scripts\python.exe -m scripts.simlab inspect <run_dir> --session self/<command_id>

# 冻结真实会话快照并分叉
.\konden-env\Scripts\python.exe -m scripts.simlab snapshot create --home <源home> --workspace <源workspace> --out .tools/snapshots/baseline --json

# 人类手工单步调试（Agent 自动化不要使用）
.\konden-env\Scripts\python.exe -m scripts.simlab interactive ci_variant_b --live
```
