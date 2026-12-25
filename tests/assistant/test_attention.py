import asyncio
from unittest.mock import AsyncMock

import pytest

from konden.assistant.conversation import Page
from konden.assistant.inputs import InputConflict
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig
from konden.paths import KondenHome
from tests.assistant.test_fork import rest, result
from tests.assistant.test_main_session import reply

pytestmark = pytest.mark.usefixtures("manual_self")


def test_note_survives_restart_without_becoming_a_reply_or_bookmark(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        llm.chat.side_effect = [
            result("write_note", text="选哪天？"), result("write_note", text="周日走短线吗？"),
            result("write_note"),
        ]
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, None) as main:
            for key, expected in (("写便签", "选哪天？"), ("改便签", "周日走短线吗？")):
                await main.send(key, delivery_id=key)
                await main.wait_idle()
                view = await main.conversation()
                assert view["note"]["text"] == expected
                assert view["messages"][view["head"]]["text"] == key
                assert view["marks"] == [next(iter(view["messages"]))]
                # A caller editing a returned snapshot must not change subsequent views.
                view["messages"][view["head"]]["attachments"].append({"name": "forged"})
                view["note"]["text"] = "forged"
                view = await main.conversation()
                assert not view["messages"][view["head"]]["attachments"]
                assert view["note"]["text"] == expected
        async with open_main_session(home, config, None) as main:
            cursor = {"space": view["space"], "after": view["revision"]}
            status = await main.conversation(**cursor)
            assert set(status) == {
                "space", "revision", "busy", "failure", "agents",
                "approvals", "controls", "authorizations", "questions",
            }
            assert not status["busy"]
            # Equal revisions from different data roots cannot share a conversation.
            assert (await main.conversation(space="other", after=view["revision"]))["note"] == view["note"]
            await main.send("清空", delivery_id="clear")
            await main.wait_idle()
            after = await main.conversation(**cursor)
            assert after["note"] is None
            assert [m["text"] for m in after["messages"].values()] == ["清空"]
            assert llm.chat.await_count == 3

    asyncio.run(run())


def test_nested_bookmark_isolates_later_turns_without_rewinding_history(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        llm.chat.side_effect = [reply(t) for t in ("周六去西湖", "改到周日", "我来复测", "周日出发", "带伞", "复测完成", "带水")]
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, None) as main:
            async def say(text, key, anchor=None):
                await main.send(text, delivery_id=key, reply_to=anchor)
                await main.wait_idle()
                return (await main.conversation())["head"]

            c = await say("杭州半日游", "trip")
            await main.bookmark(c, True, delivery_id="pin")
            changed = await say("改成周日吧", "change")
            with pytest.raises(InputConflict):
                await main.send("复测笔记同步", delivery_id="test", reply_to=c, new_conversation=True)
            await main.send("复测笔记同步", delivery_id="test", new_conversation=True)
            await main.wait_idle()
            fresh = await main.conversation()
            f = fresh["head"]
            first = fresh["messages"][fresh["messages"][f]["parent"]]
            assert first["parent"] is None
            assert first["text"] == "复测笔记同步"
            fresh = await main.conversation(page=Page(target=changed))
            trip = fresh["messages"][changed]["topic"]
            assert (await main.conversation())["marks"] == [first["id"], c, trip]
            assert list((await main.conversation(page=Page(topic=c)))["messages"]) == [trip, c]
            request = llm.chat.await_args.args[0]
            assert "改成周日吧" in str(request[:-2])
            assert request[-2]["content"] == "复测笔记同步"
            with pytest.raises(InputConflict):
                await main.send("复测笔记同步", delivery_id="test")
            with pytest.raises(InputConflict):
                await say("继续", "bad", "missing")
            g = await say("继续", "continue", c)
            assert await say("继续", "continue", c) == g
            assert llm.chat.await_count == 4
            request = llm.chat.await_args.args[0]
            conversation = "已切换对话"
            assert conversation in str(request[-3])
            assert request[-2]["content"] == "继续"
            assert "改成周日吧" in str(request[:-2]) and "复测笔记同步" in str(request[:-2])
            h = await say("还有什么？", "more")
            assert conversation not in str(llm.chat.await_args.args[0][-3])
            data = await main.conversation()
            assert data["messages"][h]["topic"] == c
            await main.bookmark(h, True, delivery_id="nested")
            retest = await say("结果呢", "again", first["id"])
            latest = await say("还带什么", "back", c)
            assert conversation in str(llm.chat.await_args.args[0][-3])
            assert "带伞" in llm.chat.await_args.args[0][-2]["content"]
            data = await main.conversation()
            assert data["marks"] == [h, first["id"], c, trip]
            assert list(data["messages"])[-1] == latest
            assert changed not in data["messages"] and retest not in data["messages"]
            assert list((await main.conversation(page=Page(topic=h)))["messages"])[-1] == h
            assert list((await main.conversation(page=Page(topic=trip)))["messages"])[-1] == changed
            path = []
            while h:
                item = data["messages"][h]
                path.append(item["text"])
                h = item["parent"]
            assert path[::-1] == ["杭州半日游", "周六去西湖", "继续", "周日出发", "还有什么？", "带伞"]
        async with open_main_session(home, config, None) as main:
            assert (await main.conversation())["messages"] == data["messages"]
            await main.bookmark(c, False, delivery_id="remove")
            after = await main.conversation()
            assert c not in after["marks"] and c in after["messages"]
            assert llm.chat.await_count == 7

    asyncio.run(asyncio.wait_for(run(), 35))

def test_explicit_delivery_reaches_the_original_bookmark_without_stealing_focus(tmp_path):
    async def run():
        llm = AsyncMock()
        config = AssistantConfig("openai/test", 200000, llm)
        async with open_main_session(KondenHome(tmp_path), config, None) as main:
            llm.chat.return_value = reply("开始检查")
            await main.send("检查布局", delivery_id="layout")
            await main.wait_idle()
            view = await main.conversation()
            root, = view["marks"]
            number = view["messages"][root]["sequence"]
            assert f"用户发言编号 {number}" in str(llm.chat.await_args.args[0])
            llm.chat.side_effect = [
                result("send_message", recipient="user", text="错误地址", reply_to=view["messages"][view["head"]]["sequence"]),
                result("send_message", recipient="user", text="检查通过", reply_to=number),
                rest(),
            ]
            await main.send("聊分身", delivery_id="fork", new_conversation=True)
            await main.wait_idle()
            assert "INVALID_ARGUMENT" in str(llm.chat.await_args.args[0])
            await main.send("还有呢", delivery_id="more")
            await main.wait_idle()
            current = await main.conversation()
            assert [m["text"] for m in current["messages"].values()] == ["聊分身", "还有呢"]
            old = await main.conversation(page=Page(topic=root))
            assert [m["text"] for m in old["messages"].values()] == ["检查布局", "开始检查", "检查通过"]

    asyncio.run(run())
