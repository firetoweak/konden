"""CLI & interactive REPL console for Konden SimLab."""
from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
import json
from pathlib import Path
import shlex
import sys

from konden.paths import KondenHome
from scripts.simlab.analyzer import AnalysisResult, analyze_run, write_reports
from scripts.simlab.clock import parse_duration
from scripts.simlab.coordinator import SimController, run_scenario
from scripts.simlab.demo_llms import demo_config_factory, live_config_factory
from scripts.simlab.models import ScheduledSimEvent, SyntheticTriggerConfig
from scripts.simlab.scenarios import BUILTIN_SCENARIOS, load_scenario
from scripts.simlab.snapshots import (
    clear_background_automation,
    create_snapshot,
    fork_snapshot,
    register_sim_mcp,
    seed_main_session_history,
)
from scripts.simlab.world import VirtualWorld


def _resolve_config_factory(args: argparse.Namespace):
    if args.live:
        config_home = KondenHome(args.config_home) if args.config_home else KondenHome.default()
        return live_config_factory(config_home=config_home, model_name=args.model), config_home
    return demo_config_factory(mode=args.demo_mode), None


def _build_synthetic_trigger(args: argparse.Namespace) -> SyntheticTriggerConfig | None:
    if getattr(args, "synthetic_poll", None):
        return SyntheticTriggerConfig(
            kind="fixed_poll",
            interval=parse_duration(args.synthetic_poll),
            message=args.synthetic_message
            or "定时巡检窗口到达：回顾最近的交流与项目状态，判断是否需要主动查证或跟进。",
        )
    if getattr(args, "synthetic_idle", None):
        return SyntheticTriggerConfig(
            kind="idle_pulse",
            interval=parse_duration(args.synthetic_idle),
            message=args.synthetic_message
            or "空闲反思窗口到达：结合过往交流，检查是否有未完线索值得主动研究，没有则安静休眠。",
        )
    return None


async def _cmd_run(args: argparse.Namespace) -> int:
    factory, config_home = _resolve_config_factory(args)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    output_dir = (
        Path(args.output).resolve()
        if args.output
        else (Path(".tools/simlab-runs") / stamp).resolve()
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    synthetic = _build_synthetic_trigger(args)
    results: list[AnalysisResult] = []

    scenario_ids = args.scenarios or list(BUILTIN_SCENARIOS)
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
            run_dir = output_dir / f"{spec.scenario_id}__{variant_label}"
            print(f"[SimLab] Running {spec.scenario_id} ({variant_label}) ...", flush=True)
            record = await run_scenario(
                spec,
                run_dir=run_dir,
                config_factory=factory,
                variant_label=variant_label,
                snapshot_dir=Path(args.snapshot).resolve() if args.snapshot else None,
                config_home=config_home,
                synthetic_override=synth_cfg,
            )
            analysis = await analyze_run(record, spec)
            results.append(analysis)
            print(
                f"  -> {analysis.diagnosis} | sim={analysis.simulated_hours}h "
                f"real={analysis.real_duration_seconds}s ({analysis.speedup_ratio}x) "
                f"wakes={analysis.metrics['wake_count']} "
                f"schedules={analysis.metrics['schedules_created']}/{analysis.metrics['schedules_fired']}",
                flush=True,
            )

    json_path, html_path = write_reports(results, output_dir)
    print(f"\n[SimLab] JSON 报告: {json_path}", flush=True)
    print(f"[SimLab] HTML 报告: {html_path}", flush=True)
    return 0


async def _cmd_interactive(args: argparse.Namespace) -> int:
    spec = load_scenario(args.scenario)
    factory, config_home = _resolve_config_factory(args)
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

    # Save initial snapshot so `reset` works interactively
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
        synthetic_trigger=_build_synthetic_trigger(args),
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


def _cmd_list(_args: argparse.Namespace) -> int:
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
        print(f"快照已创建: {dest}", flush=True)
        return 0
    if args.snapshot_action == "fork":
        home_dir, ws_dir, _ = fork_snapshot(Path(args.snapshot), Path(args.out))
        print(f"已分叉快照: home={home_dir} workspace={ws_dir}", flush=True)
        return 0
    raise ValueError(f"unsupported snapshot action: {args.snapshot_action}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.simlab",
        description="Konden 自主性虚拟验证台（离散事件跳时 + 虚拟外部世界 MCP + 快照分叉 + 事实归因）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="列出内置自主性实验场景")

    run_p = sub.add_parser("run", help="批量运行实验场景并生成对比报告")
    run_p.add_argument("scenarios", nargs="*", help="场景 ID 或 JSON 文件路径（省略则运行全部内置场景）")
    run_p.add_argument("--live", action="store_true", help="使用本机真实 Konden LLM 配置运行")
    run_p.add_argument("--demo-mode", choices=("proactive", "passive"), default="proactive",
                       help="离线演示模式下的脚本化模型行为（默认 proactive）")
    run_p.add_argument("--config-home", type=Path, help="真实 LLM 配置所在的 Konden home（默认 ~/.konden）")
    run_p.add_argument("--model", help="覆盖模型名称（仅 --live 生效）")
    run_p.add_argument("--snapshot", type=Path, help="从已冻结的快照目录分叉运行")
    run_p.add_argument("--label", default="default", help="本次运行的版本标签（用于对比表）")
    run_p.add_argument("--synthetic-poll", help="启用固定周期主动触发，如 2h")
    run_p.add_argument("--synthetic-idle", help="启用空闲反思触发，如 4h")
    run_p.add_argument("--synthetic-message", help="自定义合成触发器文案")
    run_p.add_argument("--compare-fixed-poll", help="同时附加一组固定轮询基线对照，如 2h")
    run_p.add_argument("--output", type=Path, help="输出目录（默认 .tools/simlab-runs/<时间戳>）")

    inter_p = sub.add_parser("interactive", help="启动单步交互控制台，手动拨时间/注反馈/改状态")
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
    snap_fork = snap_sub.add_parser("fork", help="从基准快照分叉出独立实验目录")
    snap_fork.add_argument("--snapshot", type=Path, required=True)
    snap_fork.add_argument("--out", type=Path, required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "list":
        return _cmd_list(args)
    if args.command == "snapshot":
        return _cmd_snapshot(args)
    if args.command == "run":
        return asyncio.run(_cmd_run(args))
    if args.command == "interactive":
        return asyncio.run(_cmd_interactive(args))
    raise AssertionError(f"unhandled command: {args.command}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
