import asyncio
from unittest.mock import AsyncMock, Mock

import httpx

from konden.channels.web import create_app


def test_writes_wake_the_reader_without_requesting_another_snapshot(tmp_path):
    async def run():
        app = create_app(None, None, tmp_path)
        main = app.state.main = AsyncMock()
        main.note_web_poll = Mock()
        main.note_typing = Mock()
        waiting = asyncio.Event()
        status = {"space": "main", "revision": 1, "busy": False, "approvals": [], "failure": None}
        latest = {**status, "revision": 2, "messages": {"m": {"text": "继续", "attachments": []}},
                  "note": {"text": "明天？"}, "approvals": [{"options": [{"name": "允许"}]}]}

        async def read(*, space, after, page=None):
            assert (space, after) == ("main", 1)
            if not waiting.is_set():
                waiting.set()
                return status
            return latest

        main.conversation.side_effect = read
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost",
                                     headers={"X-Konden": "1"}) as client:
            for path, body in (
                ("send", {"delivery_id": "d", "text": "继续"}),
                ("bookmark", {"delivery_id": "b", "message": "m", "saved": True}),
                ("answer", {"owner": "main", "question": "q", "text": "好"}),
                ("control/decision", {"owner": "main", "request": "r", "approved": False}),
                ("retry", {}),
                ("external/decision", {"owner": "main", "request": "r", "option": "allow"}),
            ):
                waiting.clear()
                pending = asyncio.create_task(client.get("/api/conversation?space=main&after=1"))
                await asyncio.wait_for(waiting.wait(), 1)
                ack = await client.post(f"/api/{path}", json=body)
                assert ack.status_code == 204 and not ack.content
                response = await asyncio.wait_for(pending, 1)
                assert response.json() == latest

    asyncio.run(run())
