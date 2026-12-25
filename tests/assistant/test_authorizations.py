"""Tests for standing authorizations: store, tool isolation, Web API, and recovery."""
import asyncio
import json
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from konden.assistant.authorizations import (
    AUTHORIZATION_REQUESTED,
    AUTHORIZATION_TOOLSET,
    LIST_AUTHORIZATIONS,
    REQUEST_AUTHORIZATION,
    AuthorizationNotFound,
    AuthorizationStore,
    authorization_bindings,
    authorization_requests_by_id,
    authorization_store,
    recover_authorization_attempts,
)
from konden.assistant.context.prompt import DEFAULT_ASSISTANT_PROMPT, DELEGATE_PROMPT
from konden.assistant.inputs import InputConflict
from konden.assistant.main import open_main_session
from konden.channels.web import create_app
from konden.config import AssistantConfig
from konden.paths import KondenHome
from konden.runtime import (
    AgentRuntime,
    CommandOutcomeReceived,
    InvokeTool,
    ModelDecision,
    SqliteJournal,
)
from tests.assistant.test_fork import rest, result
from tests.assistant.test_runner import ScriptedDecisionMaker
from tests.assistant.test_session_commands_process import action
from tests.session_scheduler import SettlingScheduler

pytestmark = pytest.mark.usefixtures("manual_self")


def test_store_grant_idempotency_inplace_update_and_revoke(tmp_path):
    """Protects standing authorization durability, idempotency, in-place updates, and immediate revocation."""
    store = AuthorizationStore(tmp_path / "authorizations.sqlite")
    first = store.grant_from_decision(
        request_id="req-1",
        scope="GitHub · firetoweak/konden",
        rule="其他检查全过且仅因 runner 容量不足导致 CI 失败时，允许 --admin squash 合并 PR。",
    )
    # Replaying the same request_id must be idempotent and never create duplicates.
    replay_record = store.grant_from_decision(
        request_id="req-1",
        scope="GitHub · firetoweak/konden",
        rule="重复调用不应覆盖或新建",
    )
    assert replay_record == first
    assert len(store.list_active()) == 1

    # In-place update via update_id replaces the existing active entry without stacking.
    updated = store.grant_from_decision(
        request_id="req-2",
        scope="GitHub · firetoweak 名下仓库",
        rule="仅因 runner 容量不足失败时允许 --admin squash 合并。",
        update_id=first.id,
    )
    assert updated.id == first.id
    assert len(store.list_active()) == 1
    assert store.list_active()[0].scope == "GitHub · firetoweak 名下仓库"

    # Direct user edit & revoke.
    edited = store.update_by_user(updated.id, scope="GitHub · firetoweak/konden", rule="用户修订后的规则")
    assert edited.rule == "用户修订后的规则"
    revoked = store.revoke_by_user(edited.id)
    assert revoked.status == "revoked"
    assert store.list_active() == []
    web_view = store.list_web()
    assert web_view["active"] == []
    assert [item["id"] for item in web_view["revoked"]] == [edited.id]

    with pytest.raises(AuthorizationNotFound):
        store.revoke_by_user(edited.id)

    # Granting with an update_id whose target was revoked creates a fresh active record.
    fresh = store.grant_from_decision(
        request_id="req-3",
        scope="GitHub · firetoweak/konden",
        rule="重新启用的规则",
        update_id=edited.id,
    )
    assert fresh.id != edited.id
    assert [item.id for item in store.list_active()] == [fresh.id]


def test_prompt_distinguishes_unauthorized_bypass_from_user_authorized_admin_action():
    """Protects against regressions where system prompt blocks user-authorized official admin options."""
    for prompt in (DEFAULT_ASSISTANT_PROMPT, DELEGATE_PROMPT):
        assert "builtin:authorizations" in prompt
        assert "获用户明确授权且当前账号合法具备对应权限时" in prompt
        assert "不要换工具绕过系统限制或待决的审批卡片" in prompt


def test_main_request_once_standing_and_delegate_read_only_isolation(tmp_path):
    """Protects end-to-end once/standing/denied lifecycle, duplicate rejection, and delegate read-only boundary."""
    async def run():
        llm = AsyncMock()
        llm.chat.side_effect = [
            # Turn 1: main loads builtin:authorizations
            action("load_toolset", toolset_id=AUTHORIZATION_TOOLSET),
            # Turn 2: main requests first authorization and rests
            result(
                REQUEST_AUTHORIZATION,
                scope="GitHub · firetoweak/konden",
                action="使用 --admin squash 合并 PR #461",
                standing_rule="其他检查全过且仅因 runner 容量不足导致 CI 失败时，允许 --admin squash 合并 PR。",
                reason="main 分支保护要求 CI 汇总通过，本次仅 macOS runner 排队取消。",
            ),
            # Turn 3: after user selects 'once', main receives authorization.decided and requests another card
            result(
                REQUEST_AUTHORIZATION,
                scope="GitHub · firetoweak/konden",
                action="使用 --admin squash 合并 PR #462",
                standing_rule="其他检查全过且仅因 runner 容量不足导致 CI 失败时，允许 --admin squash 合并 PR。",
                reason="同类 runner 容量不足问题再次出现。",
            ),
            # Turn 4: after user selects 'standing' (with edited rule), main checks list_authorizations and delegates
            action(LIST_AUTHORIZATIONS),
            result("delegate", role="github-pr-watcher", task="检查长期授权约定"),
            # Delegate Turn 1: loads builtin:authorizations
            action("load_toolset", toolset_id=AUTHORIZATION_TOOLSET),
            # Delegate Turn 2: calls list_authorizations and rests
            action(LIST_AUTHORIZATIONS),
            rest(),
        ]
        home = KondenHome(tmp_path)
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, None, enable_external_events=False) as main:
            await main.send("请帮我合入 #461", delivery_id="u1")
            await main.wait_idle()

            view = await main.conversation()
            assert len(view["authorizations"]) == 1
            first_card = view["authorizations"][0]
            assert first_card["scope"] == "GitHub · firetoweak/konden"

            # Decision 1: 'once' must NOT persist to store, must wake main, and cannot be replayed.
            await main.interactions.decide_authorization("main", first_card["request"], "once")
            await main.wait_idle()
            assert authorization_store(home).list_active() == []
            with pytest.raises(InputConflict):
                await main.interactions.decide_authorization("main", first_card["request"], "once")

            view2 = await main.conversation()
            assert len(view2["authorizations"]) == 1
            second_card = view2["authorizations"][0]

            # Decision 2: 'standing' with user-edited rule persists and wakes main -> spawns delegate.
            edited_rule = "仅当非 macOS 检查全绿且 macOS 因容量不足取消时，允许 --admin squash 合并。"
            await main.interactions.decide_authorization(
                "main",
                second_card["request"],
                "standing",
                scope="GitHub · firetoweak/konden",
                rule=edited_rule,
            )
            await main.wait_idle()
            # Wait for delegate to finish its turns as well.
            delegates = [
                sid for sid in main._host.workers.live if sid.startswith("main/")
            ]
            for sid in delegates:
                await main._host.workers.wait_idle(sid)
            # Also check journal in case delegate already went idle before we inspected live workers.
            active_records = authorization_store(home).list_active()
            assert len(active_records) == 1
            assert active_records[0].rule == edited_rule

            # Verify delegate saw ONLY list_authorizations (never request_authorization) and read the exact rule.
            delegate_calls = [
                call for call in llm.chat.await_args_list
                if any(
                    isinstance(m.get("content"), str) and "github-pr-watcher" in m["content"]
                    for m in call.args[0]
                )
            ]
            assert len(delegate_calls) >= 2
            delegate_tools_after_load = {
                tool["function"]["name"] for tool in delegate_calls[-1].kwargs["tools"]
            }
            assert LIST_AUTHORIZATIONS in delegate_tools_after_load
            assert REQUEST_AUTHORIZATION not in delegate_tools_after_load
            tool_messages = [
                json.loads(m["content"]) for m in delegate_calls[-1].args[0] if m["role"] == "tool"
            ]
            auth_reads = [m for m in tool_messages if m.get("code") == "AUTHORIZATIONS_READ"]
            assert len(auth_reads) == 1
            assert auth_reads[0]["data"]["authorizations"][0]["rule"] == edited_rule

    asyncio.run(asyncio.wait_for(run(), 30))


def test_web_api_authorizations_decision_update_and_revoke(tmp_path):
    """Protects Web endpoints for deciding cards and editing/revoking standing authorizations."""
    llm = AsyncMock()
    llm.chat.side_effect = [
        action("load_toolset", toolset_id=AUTHORIZATION_TOOLSET),
        result(
            REQUEST_AUTHORIZATION,
            scope="GitHub · firetoweak/konden",
            action="使用 --admin 合并 #461",
            standing_rule="runner 容量不足时允许 --admin 合并。",
            reason="分支保护阻断普通合并。",
        ),
        result("send_message", recipient="user", text="已按长期授权处理。"),
    ]
    home = KondenHome(tmp_path / "home")
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index.html").write_text("<html></html>", encoding="utf-8")
    config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
    app = create_app(home, config, assets)
    headers = {"x-konden": "1"}

    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/api/send", headers=headers, json={"delivery_id": "d1", "text": "合入 #461"}).status_code == 204
        # Poll until pending authorization card appears (using long-poll cursor).
        card = None
        params = {}
        for _ in range(30):
            snap = client.get("/api/conversation", headers=headers, params=params).json()
            if snap.get("authorizations"):
                card = snap["authorizations"][0]
                break
            params = {"space": snap["space"], "after": snap["revision"]}
        assert card is not None

        # Decide standing with edited rule.
        res = client.post(
            "/api/authorizations/decision",
            headers=headers,
            json={
                "owner": card["owner"],
                "request": card["request"],
                "decision": "standing",
                "scope": "GitHub · 个人仓库",
                "rule": "确认仅 runner 容量不足时允许 --admin squash 合并。",
            },
        )
        assert res.status_code == 204

        # Duplicate decision rejected with 409.
        dup = client.post(
            "/api/authorizations/decision",
            headers=headers,
            json={"owner": card["owner"], "request": card["request"], "decision": "denied"},
        )
        assert dup.status_code == 409

        # Settings GET / update / revoke.
        listed = client.get("/api/authorizations", headers=headers).json()
        assert len(listed["active"]) == 1
        auth_id = listed["active"][0]["id"]
        assert listed["active"][0]["scope"] == "GitHub · 个人仓库"

        updated = client.post(
            "/api/authorizations/update",
            headers=headers,
            json={"id": auth_id, "scope": "GitHub · firetoweak/konden", "rule": "收紧到单一仓库"},
        )
        assert updated.status_code == 200
        assert updated.json()["active"][0]["rule"] == "收紧到单一仓库"

        revoked = client.post("/api/authorizations/revoke", headers=headers, json={"id": auth_id})
        assert revoked.status_code == 200
        assert revoked.json()["active"] == []
        assert len(revoked.json()["revoked"]) == 1

        # Revoking again returns 409.
        again = client.post("/api/authorizations/revoke", headers=headers, json={"id": auth_id})
        assert again.status_code == 409


def test_recover_authorization_attempts_completes_committed_request_outcome(tmp_path):
    """Protects crash recovery when request_authorization committed its fact before recording outcome."""
    async def run():
        sid = "main"
        journal = SqliteJournal(tmp_path / "journal.sqlite")
        store = AuthorizationStore(tmp_path / "authorizations.sqlite")
        args = {
            "scope": "GitHub · firetoweak/konden",
            "action": "合入 #461",
            "standing_rule": "runner 不足时允许 --admin",
            "reason": "分支保护阻断",
        }
        decision = ModelDecision(command_requests=(InvokeTool(REQUEST_AUTHORIZATION, tuple(args.items())),))

        async def interrupted_sink(*_args):
            raise RuntimeError("lost receipt")

        runtime = AgentRuntime(
            journal,
            ScriptedDecisionMaker((lambda _: decision,)),
            authorization_bindings(store, journal, interrupted_sink, delegated=False),
        )
        scheduler = SettlingScheduler(runtime, sid)
        await runtime.create_session(sid)
        await runtime.receive_user_message(sid, "请合入 #461", delivery_id="start")
        try:
            await scheduler.wake(sid)
            with pytest.raises(RuntimeError, match="lost receipt"):
                await scheduler.join()
        finally:
            await scheduler.close()

        # Recover twice to verify idempotent receipt completion.
        await recover_authorization_attempts(journal, sid, None)
        await recover_authorization_attempts(journal, sid, None)

        events = await journal.snapshot(sid)
        (request_id,) = authorization_requests_by_id(events)
        (outcome,) = (e.payload for e in events if isinstance(e.payload, CommandOutcomeReceived))
        assert outcome.outcome.value["code"] == "AUTHORIZATION_REQUESTED"
        assert request_id == outcome.command_id
        assert sum(getattr(e.payload, "fact_type", None) == AUTHORIZATION_REQUESTED for e in events) == 1

    asyncio.run(run())
