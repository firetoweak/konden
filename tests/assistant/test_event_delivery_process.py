"""A real Worker must not decide twice when an admitted event loses its receipt."""
import asyncio
from datetime import UTC, datetime
from functools import partial

import pytest

from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import HostSupervisor
from konden.events.types import EVENT_FACT, DeliveryUnavailable, ExternalEvent
from konden.paths import KondenHome
from konden.runtime import DomainFactCommitted
from tests.fixtures.session_worker import ProcessLlm, config_for

pytestmark = pytest.mark.process


class CountingLlm(ProcessLlm):
    def __init__(self, workspace):
        super().__init__(workspace)
        self.calls = 0

    async def chat(self, *args, **kwargs):
        self.calls += 1
        return await super().chat(*args, **kwargs)


class QuietMail:
    async def readiness(self, *, refresh=False):
        return {"ready": True}

    async def events(self, cursor, *, catch_up=True):
        queue = asyncio.Queue()
        while True:
            yield await queue.get()


def test_host_restart_replays_original_event_after_worker_admission_loses_ack(tmp_path):
    async def scenario():
        home = KondenHome(tmp_path / "home")
        model = CountingLlm(tmp_path)

        def new_host():
            host = HostSupervisor(SessionStore(home.runtime_sessions_root), partial(config_for, tmp_path),
                                  home, None, llm=model)
            host.events.adapter = QuietMail()
            return host

        first = new_host()
        try:
            session = (await first.create_agent(name="Mail")).session_id
            await first.wait_quiescent(session)
            initial_calls = model.calls
            subscription = await first.events.subscribe("subscribe", session, {"source": "mail"})
            assert subscription["ok"]
            event = ExternalEvent("mail", "mail:agently", "mail:agently:msg_restart", "mail_received",
                                  datetime.now(UTC), {"sender": "sender@example.test", "subject": "restart"},
                                  {"body": "资料"})
            await first.events.accept(event)
            original = first.events.store.pending()[0]
            cursor_before = first.events.store.cursor(event.source_key)
            deliver = first.events.deliver

            async def lose_receipt(bot, fact):
                await deliver(bot, fact)
                await first.wait_quiescent(bot)
                raise DeliveryUnavailable("receipt lost after Journal admission")

            first.events.deliver = lose_receipt
            await first.events.deliver_pending()
            assert first.events.store.pending()[0]["delivery_id"] == original["delivery_id"]
            assert first.events.store.cursor(event.source_key) == cursor_before
            assert model.calls == initial_calls + 1
            handled_calls = model.calls
        finally:
            await first.close()

        resumed = new_host()
        try:
            await resumed.resume_unfinished_sessions()
            assert resumed.events.store.pending()[0]["fact_json"] == original["fact_json"]
            async with asyncio.TaskGroup() as group:
                resumed.start_automation(group)
                async with asyncio.timeout(30):
                    while resumed.events.store.pending():
                        await asyncio.sleep(.02)
                await resumed.wait_quiescent(session)
                assert model.calls == handled_calls
                facts = [record for record in await resumed.store.journal(session).snapshot(session)
                         if isinstance(record.payload, DomainFactCommitted) and record.payload.fact_type == EVENT_FACT]
                assert len(facts) == 1
                assert facts[0].delivery.delivery_id == original["delivery_id"]
                assert event.event_id in resumed.events.store.cursor(event.source_key)["message_ids"]
                assert len(resumed.events.store.recent(session)) == 1
                await resumed.close()
        finally:
            if not resumed.closed:
                await resumed.close()

    asyncio.run(scenario())
