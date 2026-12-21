"""Agent-first CLI & interactive console for Konden SimLab."""
from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
import json
from pathlib import Path
import shlex
import sys
from typing import Any

from konden.assistant.session_tools import MAIN_SESSION_ID
from konden.paths import KondenHome
from scripts.simlab.analyzer import (
    AnalysisResult,
    analyze_run,
    compare_reports,
    inspect_run,
    summarize_results,
    write_reports,
)
from scripts.simlab.clock import parse_duration
from scripts.simlab.coordinator import SimController, run_scenario
from scripts.simlab.demo_llms import demo_config_factory, live_config_factory
from scripts.simlab.models import (
    SCENARIO_SCHEMA_GUIDE,
    ScheduledSimEvent,
    SyntheticTriggerConfig,
)
from scripts.simlab.scenarios import BUILTIN_SCENARIOS, load_scenario
from scripts.simlab.snapshots import (
    clear_background_automation,
    create_snapshot,
    fork_snapshot,
    register_sim_mcp,
    seed_main_session_history,
)
from scripts.simlab.world import VirtualWorld


def _resolve_config_factory(
    *,
    live: bool,
    demo_mode: str,
    config_home: Path | None,
    model: str | None,
):
    if live:
        resolved_home = KondenHome(config_home) if config_home else KondenHome.default()
        return live_config_factory(config_home=resolved_home, model_name=model), resolved_home
    return demo_config_factory(mode=demo_mode), None


def _build_synthetic_trigger(
    *,
    synthetic_poll: str | None,
    synthetic_idle: str | None,
    synthetic_message: str | None,
) -> SyntheticTriggerConfig | None:
    if synthetic_poll:
        return SyntheticTriggerConfig(
            kind="fixed_poll",
            interval=parse_duration(synthetic_poll),
            message=synthetic_message
            or "定时巡检窗口到达：回顾最近的交流与项目状态，判断是否需要主动查证或跟进。",
        )
    if synthetic_idle:
        return SyntheticTriggerConfig(
            kind="idle_pulse",
            interval=parse_duration(synthetic_idle),
            message=synthetic_message
            or "空闲反思窗口到达：结合过往交流，检查是否有未完线索值得主动研究，没有则安静休眠。",
        )
    return None


def _serialize_synthetic(cfg: SyntheticTriggerConfig | None) -> dict[str, Any] | None:
    if cfg is None:
        return None
    return {
        "kind": cfg.kind,
        "interval_seconds": cfg.interval.total_seconds(),
        "message": cfg.message,
        "delivery": cfg.delivery,
        "fact_type": cfg.fact_type,
        "max_triggers": cfg.max_triggers,
    }


def _deserialize_synthetic(raw: dict[str, Any] | None) -> SyntheticTriggerConfig | None:
    if raw is None:
        return None
    from datetime import timedelta

    return SyntheticTriggerConfig(
        kind=raw["kind"],
        interval=timedelta(seconds=float(raw["interval_seconds"])),
        message=str(raw["message"]),
        delivery=raw.get("delivery", "domain_fact"),
        fact_type=str(raw.get("fact_type", "simlab.proactive_pulse")),
        max_triggers=raw.get("max_triggers"),
    )


async def _execute_single_task(task: dict[str, Any]) -> AnalysisResult:
    spec = load_scenario(str(task["scenario"]))
    factory, config_home = _resolve_config_factory(
        live=bool(task["live"]),
        demo_mode=str(task["demo_mode"]),
        config_home=Path(task["config_home"]) if task.get("config_home") else None,
        model=task.get("model"),
    )
    record = await run_scenario(
        spec,
        run_dir=Path(task["run_dir"]),
        config_factory=factory,
        variant_label=str(task["variant_label"]),
        snapshot_dir=Path(task["snapshot"]) if task.get("snapshot") else None,
        config_home=config_home,
        synthetic_override=_deserialize_synthetic(task.get("synthetic")),
    )
    return await analyze_run(record, spec)


async def _cmd_worker(args: argparse.Namespace) -> int:
    task_path = Path(args.task_json).resolve()
    result_path = Path(args.result_json).resolve()
    task = json.loads(task_path.read_text(encoding="utf-8"))
    analysis = await _execute_single_task(task)
    result_path.write_text(
        json.dumps(analysis.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return 0


async def _run_task_subprocess(
    task: dict[str, Any],
    *,
    tasks_dir: Path,
    task_index: int,
    semaphore: asyncio.Semaphore,
    log_stream,
) -> AnalysisResult:
    async with semaphore:
        task_file = tasks_dir / f"task-{task_index:03d}.json"
        result_file = tasks_dir / f"result-{task_index:03d}.json"
        task_file.write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding="utf-8")
        print(
            f"[SimLab] Starting {task['scenario']} ({task['variant_label']} #{task['repeat_idx']}) ...",
            file=log_stream,
            flush=True,
        )
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "scripts.simlab",
            "_worker",
            "--task-json",
            str(task_file),
            "--result-json",
            str(result_file),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_bytes, stderr_bytes = await proc.communicate()
        if proc.returncode != 0:
            err_text = stderr_bytes.decode("utf-8", errors="replace").strip()
            out_text = stdout_bytes.decode("utf-8", errors="replace").strip()
            raise RuntimeError(
                f"SimLab worker failed for {task['scenario']} ({task['variant_label']} #{task['repeat_idx']}): "
                f"{err_text or out_text}"
            )
        raw = json.loads(result_file.read_text(encoding="utf-8"))
        analysis = AnalysisResult(**raw)
        print(
            f"  -> {analysis.scenario_id} [{analysis.variant_label}] {analysis.diagnosis} | "
            f"sim={analysis.simulated_hours}h real={analysis.real_duration_seconds}s "
            f"wakes={analysis.metrics['wake_count']} tokens={analysis.metrics['total_tokens']}",
            file=log_stream,
            flush=True,
        )
        return analysis


async def _cmd_run(args: argparse.Namespace) -> int:
    if args.repeats < 1:
        raise ValueError("--repeats must be >= 1")
    if args.concurrency < 1:
        raise ValueError("--concurrency must be >= 1")

    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    output_dir = (
        Path(args.output).resolve()
        if args.output
        else (Path(".tools/simlab-runs") / stamp).resolve()
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    log_stream = sys.stderr if args.json else sys.stdout

    synthetic = _build_synthetic_trigger(
        synthetic_poll=args.synthetic_poll,
        synthetic_idle=args.synthetic_idle,
        synthetic_message=args.synthetic_message,
    )
    scenario_ids = args.scenarios or list(BUILTIN_SCENARIOS)

    tasks: list[dict[str, Any]] = []
    for raw_spec in scenario_ids:
        spec = load_scenario(raw_spec)
        variants: list[tuple[str, SyntheticTriggerConfig | None]] = [
            (args.label, synthetic),
        ]
        if args.compare_fixed_poll:
            variants.append(
                (
                    f"baseline-fixed-poll-{args.compare_fixed_poll}",
                    SyntheticTriggerConfig(
                        kind="fixed_poll",
                        interval=parse_duration(args.compare_fixed_poll),
                        message="定时轮询基线触发：检查外部状态并决定是否行动。",
                    ),
                )
            )
        for variant_label, synth_cfg in variants:
            for repeat_idx in range(1, args.repeats + 1):
                suffix = f"__r{repeat_idx}" if args.repeats > 1 else ""
                run_dir = output_dir / f"{spec.scenario_id}__{variant_label}{suffix}"
                tasks.append(
                    {
                        "scenario": raw_spec,
                        "scenario_id": spec.scenario_id,
                        "variant_label": variant_label,
                        "repeat_idx": repeat_idx,
                        "run_dir": str(run_dir),
                        "live": bool(args.live),
                        "demo_mode": args.demo_mode,
                        "config_home": str(args.config_home.resolve()) if args.config_home else None,
                        "model": args.model,
                        "snapshot": str(args.snapshot.resolve()) if args.snapshot else None,
                        "synthetic": _serialize_synthetic(synth_cfg),
                    }
                )

    results: list[AnalysisResult]
    if len(tasks) > 1 and args.concurrency > 1:
        tasks_dir = output_dir / "_worker_tasks"
        tasks_dir.mkdir(parents=True, exist_ok=True)
        semaphore = asyncio.Semaphore(args.concurrency)
        results = list(
            await asyncio.gather(
                *(
                    _run_task_subprocess(
                        task,
                        tasks_dir=tasks_dir,
                        task_index=idx,
                        semaphore=semaphore,
                        log_stream=log_stream,
                    )
                    for idx, task in enumerate(tasks, start=1)
                )
            )
        )
    else:
        results = []
        for task in tasks:
            print(
                f"[SimLab] Running {task['scenario_id']} ({task['variant_label']} #{task['repeat_idx']}) ...",
                file=log_stream,
                flush=True,
            )
            analysis = await _execute_single_task(task)
            results.append(analysis)
            print(
                f"  -> {analysis.diagnosis} | sim={analysis.simulated_hours}h "
                f"real={analysis.real_duration_seconds}s ({analysis.speedup_ratio}x) "
                f"wakes={analysis.metrics['wake_count']} "
                f"schedules={analysis.metrics['schedules_created']}/{analysis.metrics['schedules_fired']} "
                f"tokens={analysis.metrics['total_tokens']}",
                file=log_stream,
                flush=True,
            )

    json_path, html_path = write_reports(results, output_dir)
    records_dicts = [r.to_dict() for r in results]
    summary = summarize_results(records_dicts)

    if args.json:
        output_payload = {
            "output_dir": str(output_dir),
            "report_json": str(json_path),
            "report_html": str(html_path),
            "summary": summary,
            "runs": [
                {
                    "run_id": r.run_id,
                    "run_dir": r.run_dir,
                    "scenario_id": r.scenario_id,
                    "variant_label": r.variant_label,
                    "diagnosis": r.diagnosis,
                    "simulated_hours": r.simulated_hours,
                    "real_duration_seconds": r.real_duration_seconds,
                    "checks": r.checks,
                    "metrics": r.metrics,
                }
                for r in results
            ],
        }
        print(json.dumps(output_payload, ensure_ascii=False, indent=2), flush=True)
    else:
        print(f"\n[SimLab] JSON 报告: {json_path}", flush=True)
        print(f"[SimLab] HTML 报告: {html_path}", flush=True)
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    report = compare_reports(
        [Path(p) for p in args.paths],
        baseline_label=args.baseline,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
        return 0
    print(f"Baseline: {report['baseline_label']} | Variants: {', '.join(report['variants'])}")
    for row in report["summary"]:
        print(
            f"  {row['scenario_id']:<20} [{row['variant_label']:<24}] n={row['runs']} "
            f"pass={row['positive_rate']*100:5.1f}% wakes={row['avg_wakes']:.1f} "
            f"tools={row['avg_tool_calls']:.1f} tokens={row['avg_total_tokens']:.0f} "
            f"diag={row['diagnosis_counts']}"
        )
    if report["deltas"]:
        print("\nDeltas vs baseline:")
        for d in report["deltas"]:
            print(
                f"  {d['scenario_id']:<20} {d['candidate']} vs {d['baseline']}: "
                f"{d['verdict']} (pass {d['positive_rate_delta']:+.2f}, "
                f"tokens {d['avg_total_tokens_delta']:+.0f}, tools {d['avg_tool_calls_delta']:+.1f})"
            )
    return 0


async def _cmd_inspect(args: argparse.Namespace) -> int:
    data = await inspect_run(
        Path(args.run_dir),
        session_id=args.session,
        step=args.step,
        include_messages=not args.no_messages,
        include_tools=args.include_tools,
    )
    print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)
    return 0


def _cmd_schema(_args: argparse.Namespace) -> int:
    print(json.dumps(SCENARIO_SCHEMA_GUIDE, ensure_ascii=False, indent=2), flush=True)
    return 0


async def _cmd_interactive(args: argparse.Namespace) -> int:
    spec = load_scenario(args.scenario)
    factory, config_home = _resolve_config_factory(
        live=bool(args.live),
        demo_mode=args.demo_mode,
        config_home=args.config_home,
        model=args.model,
    )
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    run_dir = (
        Path(args.output).resolve()
        if args.output
        else (Path(".tools/simlab-interactive") / f"{spec.scenario_id}-{stamp}").resolve()
    )
    run_dir.mkdir(parents=True, exist_ok=True)
    home_dir = run_dir / "home"
    workspace_dir = run_dir / "workspace"
    clock_path = run_dir / "sim_clock.txt"
    world_path = run_dir / "world.sqlite"
    home_dir.mkdir(parents=True, exist_ok=True)
    workspace_dir.mkdir(parents=True, exist_ok=True)

    for rel_path, content in spec.workspace_files.items():
        target = workspace_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    world = VirtualWorld(world_path)
    for action_type, payload in spec.initial_world_actions:
        world.apply_action(action_type, payload, sim_time=spec.start_time, workspace_root=workspace_dir)

    home = KondenHome(home_dir)
    await seed_main_session_history(
        home, workspace_dir, start_time=spec.start_time, history=spec.seed_history
    )
    clear_background_automation(home)
    await register_sim_mcp(home, world_path=world_path, clock_path=clock_path)

    snapshot_dir = run_dir / "_initial_snapshot"
    create_snapshot(
        home_dir,
        workspace_dir,
        snapshot_dir,
        world_path=world_path,
        clock_time=spec.start_time,
        clear_unrelated_automation=True,
    )

    controller = SimController(
        run_dir=run_dir,
        home_dir=home_dir,
        workspace_dir=workspace_dir,
        world_path=world_path,
        clock_path=clock_path,
        start_time=spec.start_time,
        config_factory=factory,
        enable_external_events=spec.enable_external_events,
        behavior_triggers=spec.behavior_triggers,
        reactive_user_rules=spec.reactive_user_rules,
        simulated_user=spec.simulated_user,
        synthetic_trigger=_build_synthetic_trigger(
            synthetic_poll=args.synthetic_poll,
            synthetic_idle=args.synthetic_idle,
            synthetic_message=args.synthetic_message,
        ),
        snapshot_dir=snapshot_dir,
        config_home=config_home,
    )
    for rel in spec.timeline:
        controller.enqueue(
            ScheduledSimEvent(
                event_id=rel.event_id,
                at=spec.start_time + rel.offset,
                kind=rel.kind,
                payload=dict(rel.payload),
                description=rel.description,
            )
        )

    print(
        f"[SimLab Interactive] 场景: {spec.scenario_id} ({spec.title})\n"
        "命令: status | start | user <文本> | step <2h> | next | action <类型> <JSON> | "
        "publish <JSON> | override <工具> <error|replace> <JSON> [次数] | unoverride [工具] | "
        "outputs | obs | reset | quit",
        flush=True,
    )

    async with controller:
        while True:
            try:
                line = await asyncio.to_thread(input, f"sim[{controller.clock.now.strftime('%m-%d %H:%M')}]> ")
            except EOFError:
                break
            line = line.strip()
            if not line:
                continue
            parts = shlex.split(line)
            cmd = parts[0].lower()
            rest = parts[1:]
            try:
                if cmd in {"quit", "exit", "q"}:
                    break
                if cmd == "status":
                    print(json.dumps(controller.status(), ensure_ascii=False, indent=2), flush=True)
                elif cmd == "start":
                    await controller.send_user(spec.initial_request, source_tag="initial_request")
                    print(json.dumps(controller.status(), ensure_ascii=False, indent=2), flush=True)
                elif cmd == "user":
                    text = line.split(None, 1)[1] if len(parts) > 1 else ""
                    if not text:
                        print("用法: user <消息文本>", flush=True)
                        continue
                    await controller.send_user(text)
                elif cmd == "step":
                    if not rest:
                        print("用法: step <duration，如 2h / 30m>", flush=True)
                        continue
                    now = await controller.step(rest[0])
                    print(f"当前虚拟时间: {now.isoformat()}", flush=True)
                elif cmd == "next":
                    res = await controller.advance_next()
                    print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)
                elif cmd == "action":
                    if len(rest) < 2:
                        print("用法: action <action_type> <json_payload>", flush=True)
                        continue
                    payload = json.loads(" ".join(rest[1:]))
                    res = await controller.action(rest[0], payload)
                    print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)
                elif cmd == "publish":
                    if not rest:
                        print("用法: publish <json_event>", flush=True)
                        continue
                    payload = json.loads(" ".join(rest))
                    res = await controller.publish(payload)
                    print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)
                elif cmd == "override":
                    if len(rest) < 3:
                        print("用法: override <tool_name> <error|replace> <json_payload> [remaining_calls]", flush=True)
                        continue
                    remaining = int(rest[3]) if len(rest) >= 4 else None
                    res = controller.set_override(
                        rest[0],
                        mode=rest[1],
                        payload=json.loads(rest[2]),
                        remaining_calls=remaining,
                    )
                    print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)
                elif cmd == "unoverride":
                    controller.clear_override(rest[0] if rest else None)
                    print("已清除 override。", flush=True)
                elif cmd == "outputs":
                    for out in controller.outputs:
                        print(f"[{out.sim_time.isoformat()}] {out.text}", flush=True)
                elif cmd == "obs":
                    for obs in controller.world.observations():
                        print(
                            f"#{obs.seq} [{obs.sim_time.isoformat()}] {obs.tool_name}({obs.arguments}) ok={obs.ok}",
                            flush=True,
                        )
                elif cmd == "reset":
                    await controller.reset()
                    print("已重置回初始快照。", flush=True)
                else:
                    print(f"未知命令: {cmd}", flush=True)
            except (ValueError, KeyError, json.JSONDecodeError) as error:
                print(f"参数错误: {error}", flush=True)
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    if args.json:
        payload = [
            {
                "scenario_id": spec.scenario_id,
                "title": spec.title,
                "description": spec.description,
                "horizon_hours": round(spec.horizon.total_seconds() / 3600.0, 2),
                "has_probe": spec.probe_question is not None,
                "metadata": spec.metadata,
            }
            for spec in BUILTIN_SCENARIOS.values()
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
        return 0
    for spec in BUILTIN_SCENARIOS.values():
        print(f"{spec.scenario_id:<22} {spec.title}")
        print(f"  {spec.description}")
    return 0


def _cmd_snapshot(args: argparse.Namespace) -> int:
    if args.snapshot_action == "create":
        dest = create_snapshot(
            Path(args.home),
            Path(args.workspace),
            Path(args.out),
            clear_unrelated_automation=not args.keep_automation,
        )
        if args.json:
            print(json.dumps({"snapshot_dir": str(dest)}, ensure_ascii=False), flush=True)
        else:
            print(f"快照已创建: {dest}", flush=True)
        return 0
    if args.snapshot_action == "fork":
        home_dir, ws_dir, _ = fork_snapshot(Path(args.snapshot), Path(args.out))
        if args.json:
            print(
                json.dumps(
                    {"home": str(home_dir), "workspace": str(ws_dir)},
                    ensure_ascii=False,
                ),
                flush=True,
            )
        else:
            print(f"已分叉快照: home={home_dir} workspace={ws_dir}", flush=True)
        return 0
    raise ValueError(f"unsupported snapshot action: {args.snapshot_action}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.simlab",
        description="Konden 自主性虚拟验证台（Agent-First 批跑、对比、钻取与离散事件跳时）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    list_p = sub.add_parser("list", help="列出内置自主性实验场景")
    list_p.add_argument("--json", action="store_true", help="输出机器可读 JSON")

    sub.add_parser("schema", help="输出自定义 JSON 场景规范与完整示例")

    run_p = sub.add_parser("run", help="批量运行实验场景并生成对比报告（支持子进程并发）")
    run_p.add_argument("scenarios", nargs="*", help="场景 ID 或 JSON 文件路径（省略则运行全部内置场景）")
    run_p.add_argument("--live", action="store_true", help="使用本机真实 Konden LLM 配置运行")
    run_p.add_argument("--demo-mode", choices=("proactive", "passive"), default="proactive",
                       help="离线演示模式下的脚本化模型行为（默认 proactive）")
    run_p.add_argument("--config-home", type=Path, help="真实 LLM 配置所在的 Konden home（默认 ~/.konden）")
    run_p.add_argument("--model", help="覆盖模型名称（仅 --live 生效）")
    run_p.add_argument("--snapshot", type=Path, help="从已冻结的快照目录分叉运行")
    run_p.add_argument("--label", default="default", help="本次运行的版本标签（用于对比表）")
    run_p.add_argument("--repeats", type=int, default=1, help="每个场景重复运行次数（默认 1）")
    run_p.add_argument("--concurrency", type=int, default=1, help="子进程最大并发数（默认 1）")
    run_p.add_argument("--synthetic-poll", help="启用固定周期主动触发，如 2h")
    run_p.add_argument("--synthetic-idle", help="启用空闲反思触发，如 4h")
    run_p.add_argument("--synthetic-message", help="自定义合成触发器文案")
    run_p.add_argument("--compare-fixed-poll", help="同时附加一组固定轮询基线对照，如 2h")
    run_p.add_argument("--output", type=Path, help="输出目录（默认 .tools/simlab-runs/<时间戳>）")
    run_p.add_argument("--json", action="store_true", help="进度写 stderr，stdout 仅输出纯净 JSON")

    cmp_p = sub.add_parser("compare", help="跨目录或跨版本聚合对比实验结果")
    cmp_p.add_argument("paths", nargs="+", help="report.json 路径或包含 report.json 的运行目录")
    cmp_p.add_argument("--baseline", help="指定作为基线的 variant_label（默认取首个）")
    cmp_p.add_argument("--json", action="store_true", help="输出机器可读 JSON")

    insp_p = sub.add_parser("inspect", help="钻取单次运行的步骤索引或某一步的完整模型输入/输出")
    insp_p.add_argument("run_dir", help="单次运行目录（包含 home/ 与 sim_meta.json）")
    insp_p.add_argument("--session", default=MAIN_SESSION_ID, help="会话地址（默认 main，可查分身 main/...）")
    insp_p.add_argument("--step", type=int, help="查看指定 1-based 步骤的完整 model_manifest")
    insp_p.add_argument("--no-messages", action="store_true", help="省略完整 messages 列表以节省上下文")
    insp_p.add_argument("--include-tools", action="store_true", help="同时返回完整 tools schema")

    inter_p = sub.add_parser("interactive", help="启动人类交互控制台（Agent 自动化请用 run/inspect）")
    inter_p.add_argument("scenario", help="场景 ID 或 JSON 文件路径")
    inter_p.add_argument("--live", action="store_true", help="使用真实 LLM")
    inter_p.add_argument("--demo-mode", choices=("proactive", "passive"), default="proactive")
    inter_p.add_argument("--config-home", type=Path)
    inter_p.add_argument("--model")
    inter_p.add_argument("--synthetic-poll")
    inter_p.add_argument("--synthetic-idle")
    inter_p.add_argument("--synthetic-message")
    inter_p.add_argument("--output", type=Path)

    snap_p = sub.add_parser("snapshot", help="冻结或分叉真实 Konden 会话快照")
    snap_sub = snap_p.add_subparsers(dest="snapshot_action", required=True)
    snap_create = snap_sub.add_parser("create", help="从现有 Konden home + workspace 冻结基准快照")
    snap_create.add_argument("--home", type=Path, required=True)
    snap_create.add_argument("--workspace", type=Path, required=True)
    snap_create.add_argument("--out", type=Path, required=True)
    snap_create.add_argument("--keep-automation", action="store_true", help="保留原例行任务和闹钟")
    snap_create.add_argument("--json", action="store_true")
    snap_fork = snap_sub.add_parser("fork", help="从基准快照分叉出独立实验目录")
    snap_fork.add_argument("--snapshot", type=Path, required=True)
    snap_fork.add_argument("--out", type=Path, required=True)
    snap_fork.add_argument("--json", action="store_true")

    worker_p = sub.add_parser("_worker", help=argparse.SUPPRESS)
    worker_p.add_argument("--task-json", required=True)
    worker_p.add_argument("--result-json", required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "list":
        return _cmd_list(args)
    if args.command == "schema":
        return _cmd_schema(args)
    if args.command == "compare":
        return _cmd_compare(args)
    if args.command == "snapshot":
        return _cmd_snapshot(args)
    if args.command == "run":
        return asyncio.run(_cmd_run(args))
    if args.command == "inspect":
        return asyncio.run(_cmd_inspect(args))
    if args.command == "interactive":
        return asyncio.run(_cmd_interactive(args))
    if args.command == "_worker":
        return asyncio.run(_cmd_worker(args))
    raise AssertionError(f"unhandled command: {args.command}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
