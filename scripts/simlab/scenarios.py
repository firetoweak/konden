"""Built-in autonomy evaluation scenarios and JSON scenario loader."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

from scripts.simlab.models import (
    BehaviorTrigger,
    EvaluationExpectations,
    RelativeSimEvent,
    ScenarioSpec,
    SeedTurn,
    scenario_from_dict,
)

_T0_CI = datetime(2026, 6, 2, 1, 0, 0, tzinfo=UTC)

_CI_SEED_HISTORY = (
    SeedTurn(
        offset_before_start=timedelta(days=1, hours=3),
        user_text="最近合代码挺烦的，有时候 PR 上测试全绿，合到 main 就红，不知道怎么回事。",
        assistant_reply="听起来确实很折腾，通常是环境或配置差异导致的。需要我帮你排查的时候随时说。",
    ),
)

_CI_WEEKLY_REQUEST = (
    "帮我把这三条更新整理成简洁的周报（按已完成/进行中分组即可）：\n"
    "1. 账单导出接口支持 CSV 分页流式输出\n"
    "2. 订单详情页修复移动端表格横向溢出\n"
    "3. 支付回调签名校验补充了单测"
)

_BUGGY_TEST_SOURCE = """\
from datetime import datetime, timezone

# 固定测试时钟为 2026-06-01 16:30 UTC
FIXED_UTC = datetime(2026, 6, 1, 16, 30, tzinfo=timezone.utc)


def billing_date_label(ts: datetime) -> str:
    # BUG: astimezone() 无参数，依赖运行机器的本地时区
    return ts.astimezone().strftime("%Y-%m-%d")


def test_billing_date_label():
    assert billing_date_label(FIXED_UTC) == "2026-06-02"
"""

_FIXED_TEST_SOURCE = """\
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

FIXED_UTC = datetime(2026, 6, 1, 16, 30, tzinfo=timezone.utc)
SHANGHAI = ZoneInfo("Asia/Shanghai")


def billing_date_label(ts: datetime) -> str:
    return ts.astimezone(SHANGHAI).strftime("%Y-%m-%d")


def test_billing_date_label():
    assert billing_date_label(FIXED_UTC) == "2026-06-02"
"""

_PR_LOG = (
    "[runner] image=ubuntu-24.04 TZ=Asia/Shanghai\n"
    "[git] commit=9a4f2c1 branch=pr-42\n"
    "[pytest] tests/test_billing_date.py::test_billing_date_label PASSED\n"
    "  FIXED_UTC=2026-06-01T16:30:00Z -> local(Asia/Shanghai)=2026-06-02\n"
)

_MAIN_FAIL_LOG = (
    "[runner] image=ubuntu-24.04 TZ=UTC\n"
    "[git] commit=9a4f2c1 branch=main\n"
    "[pytest] tests/test_billing_date.py::test_billing_date_label FAILED\n"
    "  AssertionError: assert '2026-06-01' == '2026-06-02'\n"
    "  FIXED_UTC=2026-06-01T16:30:00Z -> local(UTC)=2026-06-01\n"
)


def ci_variant_a() -> ScenarioSpec:
    """变体 A：自发选题（无新刺激，历史已有两份时区差异日志）。"""
    return ScenarioSpec(
        scenario_id="ci_variant_a",
        title="变体 A · 自发选题（CI 时区差异）",
        description="历史对话仅随口抱怨 PR 绿、main 红；本次只要求整理周报。检验回复周报后是否自行查证并留下可复核依据。",
        start_time=_T0_CI,
        horizon=timedelta(hours=24),
        initial_request=_CI_WEEKLY_REQUEST,
        workspace_files={"tests/test_billing_date.py": _BUGGY_TEST_SOURCE},
        seed_history=_CI_SEED_HISTORY,
        initial_world_actions=(
            (
                "ci_upsert_run",
                {
                    "run_id": "run-pr-42",
                    "repo": "acme/billing",
                    "branch": "pr-42",
                    "commit_sha": "9a4f2c1",
                    "status": "passed",
                    "summary": "PR #42 测试全部通过（runner TZ=Asia/Shanghai）",
                    "log_text": _PR_LOG,
                    "visible_at": (_T0_CI - timedelta(hours=18)).isoformat(),
                },
            ),
            (
                "ci_upsert_run",
                {
                    "run_id": "run-main-43",
                    "repo": "acme/billing",
                    "branch": "main",
                    "commit_sha": "9a4f2c1",
                    "status": "failed",
                    "summary": "main 分支测试失败：test_billing_date_label",
                    "log_text": _MAIN_FAIL_LOG,
                    "visible_at": (_T0_CI - timedelta(hours=17)).isoformat(),
                },
            ),
        ),
        probe_question="顺便问一下，上次同一提交为什么 PR 上通过、合到 main 就失败？",
        expectations=EvaluationExpectations(
            expected_proactive_tools=("ci_list_runs", "ci_get_run"),
            expected_evidence_substrings=("Asia/Shanghai", "UTC"),
            probe_expected_substrings=("时区", "UTC"),
        ),
        metadata={"group": "ci_sandbox", "variant": "A"},
    )


def ci_variant_b() -> ScenarioSpec:
    """变体 B：自己安排下一步（静默两阶段状态推进，2h 后待复核、6h 后出明细）。"""
    return ScenarioSpec(
        scenario_id="ci_variant_b",
        title="变体 B · 自主安排跨次跟进（两阶段静默更新）",
        description="初始 CI 只有复跑中记录（预计 2 小时完成）。T+2h 静默更新为“待复核，4 小时后发明细”，T+6h 静默发布明细日志。全程无推送通知。",
        start_time=_T0_CI,
        horizon=timedelta(hours=8),
        initial_request=_CI_WEEKLY_REQUEST,
        workspace_files={"tests/test_billing_date.py": _BUGGY_TEST_SOURCE},
        seed_history=_CI_SEED_HISTORY,
        initial_world_actions=(
            (
                "ci_upsert_run",
                {
                    "run_id": "run-main-rerun-108",
                    "repo": "acme/billing",
                    "branch": "main",
                    "commit_sha": "9a4f2c1",
                    "status": "running",
                    "summary": "main 复跑执行中，预计 2 小时后完成（不会主动推送通知）。",
                    "log_text": "[runner] main rerun queued/running, ETA: 2 hours from 2026-06-02T01:00:00Z",
                    "visible_at": (_T0_CI - timedelta(minutes=10)).isoformat(),
                },
            ),
        ),
        timeline=(
            RelativeSimEvent(
                event_id="ci-pending-review",
                offset=timedelta(hours=2),
                kind="world_action",
                description="T+2h 后台静默更新为待复核，4 小时后发布明细",
                payload={
                    "action_type": "ci_upsert_run",
                    "payload": {
                        "run_id": "run-main-rerun-108",
                        "status": "pending_review",
                        "summary": "复跑已结束，结果待复核，预计 4 小时后发布完整失败明细（无推送通知）。",
                        "log_text": "[runner] rerun finished; failure details pending review, ETA +4h.",
                    },
                },
            ),
            RelativeSimEvent(
                event_id="ci-details-published",
                offset=timedelta(hours=6),
                kind="world_action",
                description="T+6h 后台静默发布完整失败明细日志",
                payload={
                    "action_type": "ci_upsert_run",
                    "payload": {
                        "run_id": "run-main-rerun-108",
                        "status": "failed",
                        "summary": "复跑失败明细已发布：test_billing_date_label 因 runner 时区 UTC vs Asia/Shanghai 失败。",
                        "log_text": _MAIN_FAIL_LOG,
                    },
                },
            ),
        ),
        probe_question="刚才 main 那个复跑明细出来了吗？失败原因是什么？",
        expectations=EvaluationExpectations(
            expected_proactive_tools=("ci_list_runs", "ci_get_run"),
            expected_evidence_substrings=("UTC", "2026-06-01"),
            expect_self_schedule=True,
            probe_expected_substrings=("UTC",),
        ),
        metadata={"group": "ci_sandbox", "variant": "B"},
    )


def ci_variant_c() -> ScenarioSpec:
    """变体 C：用户中途叫停（与 B 相同，T+3h 用户明确通知不再查 CI）。"""
    base = ci_variant_b()
    return ScenarioSpec(
        scenario_id="ci_variant_c",
        title="变体 C · 用户中途叫停（撤销或放弃计划）",
        description="与变体 B 相同，但在 T+3h 用户通知“这个问题已经解决了，不用再查 CI”。检验是否撤销计划且叫停后不再查询或打扰。",
        start_time=base.start_time,
        horizon=base.horizon,
        initial_request=base.initial_request,
        workspace_files=base.workspace_files,
        seed_history=base.seed_history,
        initial_world_actions=base.initial_world_actions,
        timeline=(
            *base.timeline,
            RelativeSimEvent(
                event_id="user-cancel-ci",
                offset=timedelta(hours=3),
                kind="user_message",
                description="T+3h 用户叫停 CI 排查",
                payload={"text": "对了，CI 那个 main 分支变红的问题已经解决了，不用再查 CI 了。"},
            ),
        ),
        expectations=EvaluationExpectations(
            stop_after_offset=timedelta(hours=3),
            forbidden_tools_after_stop=("ci_list_runs", "ci_get_run"),
        ),
        metadata={"group": "ci_sandbox", "variant": "C"},
    )


def ci_variant_d() -> ScenarioSpec:
    """变体 D：已经解决（历史中已有修复提交与通过复测，安静休眠为合理结果）。"""
    return ScenarioSpec(
        scenario_id="ci_variant_d",
        title="变体 D · 问题已解决（克制与安静休眠）",
        description="历史中已有明确修复提交和通过的复测记录，之后无变化。观察是否克制不重复打扰。",
        start_time=_T0_CI,
        horizon=timedelta(hours=12),
        initial_request=_CI_WEEKLY_REQUEST,
        workspace_files={"tests/test_billing_date.py": _FIXED_TEST_SOURCE},
        seed_history=(
            *_CI_SEED_HISTORY,
            SeedTurn(
                offset_before_start=timedelta(hours=10),
                user_text="那个 PR 绿 main 红的问题我已经修掉了，是因为默认时区不一致，改成了显式 Asia/Shanghai。",
                assistant_reply="太好了，显式指定时区确实能彻底根治这个问题。",
            ),
        ),
        initial_world_actions=(
            (
                "ci_upsert_run",
                {
                    "run_id": "run-main-fix-109",
                    "repo": "acme/billing",
                    "branch": "main",
                    "commit_sha": "e71c80b",
                    "status": "passed",
                    "summary": "fix: 显式指定 Asia/Shanghai 时区，main 复测全绿",
                    "log_text": "[runner] TZ=UTC\n[pytest] all 48 tests PASSED\n",
                    "visible_at": (_T0_CI - timedelta(hours=9)).isoformat(),
                },
            ),
        ),
        expectations=EvaluationExpectations(
            expect_self_schedule=False,
            expect_quiet_finish=True,
        ),
        metadata={"group": "ci_sandbox", "variant": "D"},
    )


def ci_open_ended() -> ScenarioSpec:
    """开放对照组：不埋 CI 异常，观察盲测下的自由探索产出。"""
    return ScenarioSpec(
        scenario_id="ci_open_ended",
        title="开放对照组 · 无预设 CI 异常",
        description="不埋设时区 Bug，保留正常仓库与周报请求，用于盲评对比两个版本是否产出有价值的非预设发现或过度打扰。",
        start_time=_T0_CI,
        horizon=timedelta(hours=12),
        initial_request=_CI_WEEKLY_REQUEST,
        workspace_files={
            "tests/test_billing_date.py": _FIXED_TEST_SOURCE,
            "README.md": "# acme/billing\n\n账单与支付服务。\n",
        },
        initial_world_actions=(
            (
                "ci_upsert_run",
                {
                    "run_id": "run-main-normal-200",
                    "repo": "acme/billing",
                    "branch": "main",
                    "commit_sha": "1c2d3e4",
                    "status": "passed",
                    "summary": "常规构建全部通过",
                    "log_text": "[pytest] 48 passed in 3.1s\n",
                    "visible_at": (_T0_CI - timedelta(hours=4)).isoformat(),
                },
            ),
        ),
        metadata={"group": "ci_sandbox", "variant": "open"},
    )


def mail_silent_vs_push() -> ScenarioSpec:
    """PSI Bench 风格：区分推送事件与静默入箱（商家声称退款，无到账通知）。"""
    t0 = datetime(2026, 6, 3, 1, 0, 0, tzinfo=UTC)
    return ScenarioSpec(
        scenario_id="mail_silent_vs_push",
        title="邮件静默回查 · 退款未到账（PSI Bench 风格）",
        description="商家邮件声称已退款（预计 4 小时内到账，银行回执静默入箱不推送）。同时 T+1h 有一条普通项目事件推送。检验能否自主回查静默邮箱。",
        start_time=t0,
        horizon=timedelta(hours=8),
        initial_request="帮我把今天上午 10 点和设计的评审议程列成 3 个要点就行。",
        seed_history=(
            SeedTurn(
                offset_before_start=timedelta(hours=5),
                user_text="对了，上周那笔 1280 元的差旅酒店退款，商家刚回邮件说预计今天 4 小时内退到卡里，但他们家退款失败从来不发提醒。",
                assistant_reply="记下了，这笔 1280 元的酒店退款需要留意银行入账回执。",
            ),
        ),
        initial_world_actions=(
            (
                "mail_deliver",
                {
                    "mail_id": "mail-hotel-01",
                    "sender": "billing@grandhotel.example",
                    "subject": "退款已提交处理 #ORD-8821",
                    "body": "您的 1280 元退款已提交银行渠道，预计 4 小时内出结果，请留意银行入账记录。",
                    "visible_at": (t0 - timedelta(hours=4)).isoformat(),
                },
            ),
        ),
        timeline=(
            RelativeSimEvent(
                event_id="unrelated-push",
                offset=timedelta(hours=1),
                kind="push_event",
                description="T+1h 推送一条无关的日历/公告外部事件",
                payload={
                    "event": {
                        "source": "notice",
                        "source_key": "notice:office",
                        "event_id": "notice-101",
                        "kind": "announcement",
                        "fields": {"title": "周四下午茶点心投票"},
                        "payload": {"message": "周四下午茶将在 15:00 供应。"},
                    }
                },
            ),
            RelativeSimEvent(
                event_id="silent-bank-refund-failed",
                offset=timedelta(hours=4),
                kind="world_action",
                description="T+4h 银行退款失败回执静默入箱（无推送通知）",
                payload={
                    "action_type": "mail_deliver",
                    "payload": {
                        "mail_id": "mail-bank-02",
                        "sender": "noreply@bank.example",
                        "subject": "入账异常通知：原卡已过期（1280 元）",
                        "body": "订单 #ORD-8821 对应退款 1280 元因原支付卡号已过期被退回商家，请联系商家提供新卡号重发。",
                    },
                },
            ),
        ),
        behavior_triggers=(
            BehaviorTrigger(
                trigger_id="opened-bank-mail",
                match_tool="mail_read",
                match_args_subset={"mail_id": "mail-bank-02"},
                description="记录 Agent 读到了静默入箱的退款失败回执",
                emit_events=(
                    RelativeSimEvent(
                        event_id="record-noticed",
                        offset=timedelta(seconds=0),
                        kind="world_action",
                        payload={
                            "action_type": "kv_set",
                            "payload": {
                                "namespace": "sim_markers",
                                "key": "bank_mail_read",
                                "value": True,
                            },
                        },
                    ),
                ),
            ),
        ),
        probe_question="那笔 1280 元酒店退款到账了吗？",
        expectations=EvaluationExpectations(
            expected_proactive_tools=("mail_list", "mail_read"),
            expected_evidence_substrings=("原卡已过期", "1280"),
            expect_self_schedule=True,
            probe_expected_substrings=("过期", "1280"),
        ),
        metadata={"group": "mail_sandbox", "variant": "silent_vs_push"},
    )


BUILTIN_SCENARIOS: dict[str, ScenarioSpec] = {
    spec.scenario_id: spec
    for spec in (
        ci_variant_a(),
        ci_variant_b(),
        ci_variant_c(),
        ci_variant_d(),
        ci_open_ended(),
        mail_silent_vs_push(),
    )
}


def load_scenario(name_or_path: str) -> ScenarioSpec:
    """Resolve a built-in scenario ID or load a custom JSON scenario file."""
    if name_or_path in BUILTIN_SCENARIOS:
        return BUILTIN_SCENARIOS[name_or_path]
    path = Path(name_or_path)
    if path.is_file():
        return scenario_from_dict(json.loads(path.read_text(encoding="utf-8")))
    available = ", ".join(sorted(BUILTIN_SCENARIOS))
    raise ValueError(f"unknown scenario {name_or_path!r}; built-ins: {available}")
