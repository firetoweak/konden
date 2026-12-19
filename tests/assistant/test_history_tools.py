import asyncio
from io import BytesIO
import json
from unittest.mock import AsyncMock

from konden.assistant.compact.store import CompactStore
from konden.assistant.history_tools import tools
from konden.assistant.host.session_store import SessionStore
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage
from konden.paths import KondenHome
from tests.assistant.test_fork import result
from tests.assistant.test_session_commands_process import action


def test_return_after_compaction_can_recover_source_and_execution_without_memory(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        llm.chat.side_effect = [
            result("write_note", text="蓝色核对单"),
            LLMCallResult(LLMResponse(content="交接"), LLMUsage(input_tokens=110, output_tokens=5)),
        ]
        async with open_main_session(home, AssistantConfig("openai/gpt-6.1-sol", 100, llm), None) as main:
            await main.send("核对西湖路线", delivery_id="a")
            await main.wait_idle()
            view = await main.conversation()
            anchor = view["head"]
            number = view["messages"][anchor]["sequence"]
            store = CompactStore(home.runtime_sessions_root)
            while store.status("main").compact_count == 0:
                await asyncio.sleep(.02)

        llm.chat.side_effect = [
            result("send_message", recipient="user", text="已改周日"),
            action("load_toolset", toolset_id="builtin:history"),
            action("read_conversation", bookmark=number),
            action("read_trace", message=number),
            action("rest"),
        ]
        async with open_main_session(home, AssistantConfig("openai/gpt-6.1-sol", 200000, llm), None) as main:
            await main.send("更正为周日", delivery_id="b", new_conversation=True)
            await main.wait_idle()
            await main.send("那个事情怎么样了？", delivery_id="c", reply_to=anchor)
            await main.wait_idle()
            initial, loaded, read, traced = [call.args[0] for call in llm.chat.await_args_list[-4:]]
            assert "核对西湖路线" not in str(initial) and "更正为周日" in str(initial)
            assert f"所在对话起点 {number}" in str(initial[-2])
            assert loaded[:len(initial)] == initial
            messages = json.loads(read[-1]["content"])["data"]["items"]
            assert [m["text"] for m in messages] == ["核对西湖路线", "那个事情怎么样了？"]
            trace = json.loads(traced[-1]["content"])["data"]
            assert trace["request"] == messages[0]
            call, = trace["items"][0]["calls"]
            assert call["tool"] == "write_note" and call["result"]["ok"]
            assert "蓝色核对单" in call["arguments"]

    asyncio.run(asyncio.wait_for(run(), 40))


def test_history_pages_distinguish_bookmark_from_source_and_search_removed_marks(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        llm.chat.side_effect = [result("send_message", recipient="user", text=t) for t in ("Alpha", "原后文", "新后文")]
        async with open_main_session(home, AssistantConfig("openai/gpt-6.1-sol", 200000, llm), None) as main:
            file = main.attachments.save_file_stream(BytesIO(b"draft"), "plan.txt")
            await main.send("开始", delivery_id="a", artifact_refs=(file.attachment_id,))
            await main.wait_idle()
            anchor = (await main.conversation())["head"]
            await main.bookmark(anchor, True, delivery_id="pin")
            await main.send("原问题", delivery_id="b")
            await main.wait_idle()
            await main.send("新问题", reply_to=anchor, delivery_id="c")
            await main.wait_idle()
            await main.bookmark(anchor, False, delivery_id="remove")
            read, search, trace = tools(SessionStore(home.runtime_sessions_root), main.attachments)
            hit, = (await search.execute({"query": "alpha"}))["data"]["items"]
            assert not hit["saved"]
            n = hit["message"]
            source = (await read.execute({"message": n}))["data"]
            assert source["items"][-1]["text"] == "原后文"
            last = (await read.execute({"bookmark": n, "limit": 2}))["data"]
            assert [m["text"] for m in last["items"]] == ["新问题", "新后文"]
            first = (await read.execute({"bookmark": n, "before": last["before"]}))["data"]
            assert first["items"][-1] == hit
            assert first["items"][0]["attachments"] == [{"id": file.attachment_id, "name": "plan.txt", "type": "file"}]
            assert (await read.execute({"bookmark": n, "after": first["after"]}))["data"] == last
            assert (await trace.execute({"message": n}))["data"]["request"]["text"] == "开始"
            assert not (await read.execute({"bookmark": n, "message": source["items"][-1]["message"]}))["ok"]
            assert not (await search.execute({"query": " "}))["ok"]
            assert not (await trace.execute({"message": True}))["ok"]

    asyncio.run(asyncio.wait_for(run(), 40))
