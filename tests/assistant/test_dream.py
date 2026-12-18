import asyncio
import json
from unittest.mock import AsyncMock

from konden.assistant.experience import REVIEW, completed
from konden.assistant.host.session_store import SessionStore
from konden.assistant.main import open_main_session
from konden.assistant.personal_memory import personal_memory_store
from konden.config import AssistantConfig
from konden.paths import KondenHome
from konden.runtime import DomainFactCommitted
from tests.assistant.test_session_commands_process import action


def test_fresh_dreams_trace_sources_and_resume_from_last_completed_review(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        sessions = SessionStore(home.runtime_sessions_root)
        store = personal_memory_store(home)
        reviews, dreams = [], []
        main_calls = []

        async def chat(messages, model, tools, **kwargs):
            review = next((json.loads(m["content"])["data"] for m in messages
                           if str(m["content"]).startswith('{"fact": "dream.review"')), None)
            if review is not None:
                dreams.append(messages)
                assert {t["function"]["name"] for t in tools} == {
                    "rest", "read_experience", "read_personal_memory", "update_personal_memory", "archive_session"}
                if len(dreams) == 1:
                    reviews.append(review)
                    return action("read_experience", session="main", query="violet")
                if len(dreams) == 2:
                    assert "violet" in str(messages)
                    return action("update_personal_memory", version=0, content="violet")
                if len(dreams) == 4:
                    reviews.append(review)
                    assert "EXPERIENCE" not in str(messages)
                return action("rest")
            main_calls.append(messages)
            if len(main_calls) in (1, 5):
                return action("start_dream")
            if len(main_calls) == 3:
                assert "[M1.1] violet" in str(messages)
                return action("load_toolset", toolset_id="builtin:memory")
            if len(main_calls) == 4:
                return action("read_experience", ref="M1.1")
            return action("rest")

        llm.chat.side_effect = chat
        for i in range(2):
            async with open_main_session(home, config, None) as main:
                await main.send("violet" if not i else "trace", delivery_id=str(i))
                await main.wait_idle()
                while True:
                    ids = [s for s in await sessions.identities() if s.startswith("dream/")]
                    if len(ids) == i + 1 and all([completed(await sessions.journal(s).snapshot(s)) for s in ids]):
                        break
                    await asyncio.sleep(.05)
        assert len(dreams) == 4
        assert all("<capability_catalog>" not in str(messages) for messages in dreams)
        assert store.origin("M1.1")[0] in ids
        assert "EXPERIENCE" in str(main_calls[4])
        assert reviews[1]["sessions"][0]["start"] == reviews[0]["sessions"][0]["end"] + 1
        events = await sessions.journal("main").snapshot("main")
        assert not any(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == REVIEW for e in events)

    asyncio.run(asyncio.wait_for(run(), 30))


def test_daily_review_is_opt_in_and_manual_request_goes_to_main(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        llm.chat.return_value = action("rest")
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, None) as main:
            assert not (await main.dreams.view())["enabled"]
            main.dreams.schedule("03:12")
            main.dreams.schedule("04:23")
            assert (await main.dreams.view())["time"] == "04:23"
            main.dreams.schedule(None)
        async with open_main_session(home, config, None) as main:
            view = await main.dreams.view()
            assert view["time"] == "04:23" and not view["enabled"]
            await main.dreams.request("manual")
            await main.wait_idle()
            assert "dream.request" in str(llm.chat.await_args.args[0])
            assert await SessionStore(home.runtime_sessions_root).identities() == ("main",)

    asyncio.run(run())
