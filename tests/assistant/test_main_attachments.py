import asyncio
from io import BytesIO
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from PIL import Image
import pytest

from konden.assistant.attachments import AttachmentGateway
from konden.assistant.context.projection import SYSTEM_EVENT_TAG, unwrap_xml
from konden.assistant.experience import directory
from konden.assistant.host.session_store import SessionStore
from konden.assistant.inputs import InputConflict
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig
from konden.paths import KondenHome
from konden.runtime import DomainFactCommitted
from tests.assistant.test_fork import assignment, result
from tests.assistant.test_session_commands_process import action

pytestmark = pytest.mark.usefixtures("manual_self")


def test_self_can_review_unopened_attachments_but_not_unsent_uploads(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        image = BytesIO()
        Image.new("RGB", (2, 2)).save(image, format="PNG")
        letter = "x" * 5999 + "你好"
        llm.chat.return_value = action("rest")
        async with open_main_session(home, config, None) as main:
            store = main.attachments
            store.save_file_stream(BytesIO(b"unsent"), "letter.md")
            file = store.save_file_stream(BytesIO(letter.encode()), "letter.md")
            picture = store.save_image(image.getvalue(), "image/png")
            await main.send("交接", delivery_id="letter", artifact_refs=(file.attachment_id, picture.attachment_id))
            await main.wait_idle()
            # 模型调用的存档也带引用，不能把它算作第三个可查阅的附件。
            entry, = await directory(main._host.store)
            assert entry["counts"]["attachments"] == 2

        responses = []

        async def chat(messages, model, tools, **kwargs):
            if "你的通信地址是 self" not in messages[0]["content"]:
                return action("rest")
            if not responses:
                responses.append(None)
                return action("read_experience", session="main", query="交接")
            result = json.loads(next(m["content"] for m in reversed(messages) if m["role"] == "tool"))
            responses.append(result)
            if len(responses) == 2:
                row = responses[1]["data"]["records"][0]
                assert row["attachments"] == [{"index": 1, "name": "letter.md"}, {"index": 2, "image": True}]
                assert "unsent" not in str(messages)
                return action("read_attachment", sequence=row["sequence"], index=1)
            seq = responses[1]["data"]["records"][0]["sequence"]
            if len(responses) == 3:
                return action("read_attachment", sequence=seq, offset=result["data"]["next_offset"])
            if len(responses) == 4:
                assert responses[2]["data"]["content"] + result["data"]["content"] == letter
                return action("read_attachment", sequence=seq, index=2)
            if len(responses) == 5:
                assert "data:image/png;base64," in str(messages)
                return action("read_attachment", sequence=seq, index=3)
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, None) as main:
            await main.dreams.request("review")
            await main._host.workers.wait_idle("self")
        assert len(responses) == 6 and responses[-1]["code"] == "UNKNOWN_ATTACHMENT"

    asyncio.run(asyncio.wait_for(run(), 30))


def test_attachment_selection_is_scoped_and_survives_reopen(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        image = BytesIO()
        Image.new("RGB", (2, 2)).save(image, format="PNG")
        child = asyncio.Event()
        async with open_main_session(home, config, None) as main:
            store = main.attachments
            first, second, draft = [store.save_file_stream(BytesIO(data), "same.txt").attachment_id
                                    for data in (b"original", b"other", b"unsent")]
            picture = store.save_image(image.getvalue(), "image/png").attachment_id
            refs = (first, second, picture)
            calls = []

            async def chat(messages, model, tools, **kwargs):
                calls.append(messages)
                if len(calls) == 1:
                    return result("delegate", task="invalid", attachments=[draft])
                if len(calls) == 2:
                    assert "INVALID_ATTACHMENT" in str(messages)
                    return result("delegate", task="check", attachments=[first])
                child.set()
                return action("rest")

            llm.chat.side_effect = chat
            await main.send("check", delivery_id="a", artifact_refs=refs)
            await main.wait_idle()
            await main.send("again", delivery_id="b")
            await main.wait_idle()
            await asyncio.wait_for(child.wait(), 15)
            assert "data:image/png;base64," in str(calls[0])
            assert "data:image/png;base64," not in str(calls[2])
            with pytest.raises(InputConflict):
                await main.send("check", delivery_id="a", artifact_refs=(second, first, picture))
        sessions = SessionStore(home.runtime_sessions_root)
        identity, = [s for s in await sessions.identities() if s.startswith("main/")]
        events = await sessions.journal(identity).snapshot(identity)
        shared, = [e for e in events if isinstance(e.payload, DomainFactCommitted)
                   and e.payload.fact_type == "session.delegated"]
        ref, = shared.artifact_refs
        materials = AttachmentGateway(home.runtime_sessions_root).for_session(identity)
        assert materials.read(ref) == b"original"
        assert not any(materials.owns(i) for i in (second, draft, picture))
        async with open_main_session(home, config, None) as main:
            await main.send("check", delivery_id="a", artifact_refs=refs)
            await main.wait_idle()
            view = await main.conversation()
            message = next(iter(view["messages"].values()))
            assert [a["id"] for a in message["attachments"]] == list(refs)
            assert len(view["messages"]) == 2

    asyncio.run(run())


def test_fork_sends_snapshot_and_only_main_decides_to_forward_it(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        delivered = asyncio.Event()
        sink = Mock(side_effect=lambda *_: delivered.set())
        source = None

        async def chat(messages, model, tools, **kwargs):
            nonlocal source
            if origin := assignment(messages):
                source = Path(origin["directory"]) / "report.txt"
                source.write_bytes(b"original")
                if "FILE_UNAVAILABLE" not in str(messages):
                    return action("send", target="main", text="invalid", path="../report.txt")
                return result("send", target="main", text="report", path=source.name)
            incoming = [
                json.loads(inner)["data"] for m in messages
                if isinstance(m["content"], str)
                and (inner := unwrap_xml(m["content"], SYSTEM_EVENT_TAG)) is not None
                and inner.startswith('{"fact": "session.message"')
            ]
            if not incoming:
                return result("delegate", task="report")
            item, = incoming
            attachment = item["attachment"]
            source.write_bytes(b"changed")
            assert Path(attachment["path"]).read_bytes() == b"original"
            sink.assert_not_called()
            if "FILE_UNAVAILABLE" not in str(messages):
                return action("send_file", attachment_id=draft)
            return result("send_file", attachment_id=attachment["id"])

        llm.chat.side_effect = chat
        async with open_main_session(home, config, sink) as main:
            draft = main.attachments.save_file_stream(BytesIO(b"draft"), "other.txt").attachment_id
            await main.send("report", delivery_id="a")
            await asyncio.wait_for(delivered.wait(), 10)
            await main.wait_idle()
        async with open_main_session(home, config, sink) as main:
            _, reply = (await main.conversation())["messages"].values()
            file, = reply["attachments"]
            assert main.attachments.read(file["id"]) == b"original"
            assert file["name"] == "report.txt"
            sink.assert_called_once()

    asyncio.run(run())


def test_file_delivery_recovers_snapshot_after_lost_ack_and_source_replacement(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        llm.chat.return_value = result("send_file", path="report.txt")
        lost = Mock(side_effect=ConnectionError("lost acknowledgement"))
        source = tmp_path / "workspace" / "report.txt"
        async with open_main_session(home, config, lost) as main:
            source.write_bytes(b"original")
            await main.send("report", delivery_id="request")
            with pytest.raises(ConnectionError, match="lost acknowledgement"):
                await main.wait_idle()
        source.write_bytes(b"replacement")
        recovered = Mock()
        async with open_main_session(home, config, recovered) as main:
            await main.wait_idle()
            _, message = (await main.conversation())["messages"].values()
            attachment, = message["attachments"]
            assert message["text"] == ""
            assert attachment["name"] == "report.txt"
            assert main.attachments.read(attachment["id"]) == b"original"
        recovered.assert_called_once_with(*lost.call_args.args)
        llm.chat.assert_awaited_once()

    asyncio.run(run())


def test_file_delivery_accepts_outside_files_rejects_directories_and_keeps_original_image(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        outside = tmp_path / "external.txt"
        outside.write_bytes(b"outside")
        llm.chat.side_effect = [
            action("send_file", path=str(tmp_path)),
            action("send_file", path=str(outside), text="from outside"),
            result("send_file", path="image.png", text="preview"),
        ]
        async with open_main_session(home, config, None) as main:
            path = tmp_path / "workspace" / "image.png"
            Image.new("RGB", (2500, 2)).save(path)
            await main.send("picture", delivery_id="image")
            await main.wait_idle()
            assert "FILE_UNAVAILABLE" in str(llm.chat.await_args.args[0])
            _, outside_reply, image_reply = (await main.conversation())["messages"].values()
            outside_att, = outside_reply["attachments"]
            assert outside_reply["text"] == "from outside"
            assert main.attachments.read(outside_att["id"]) == b"outside"
            image, = image_reply["attachments"]
            assert image_reply["text"] == "preview" and image["mime"] == "image/png"
            assert main.attachments.read(image["id"]) == path.read_bytes()

    asyncio.run(run())
