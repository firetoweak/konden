"""A real Worker exits at either side of its private-message side effect."""
from __future__ import annotations

import os

from konden.assistant.agent_messages import SEND_MESSAGE
from tests.fixtures.session_worker import config_for


def interrupted_send_config(root, when):
    from konden.assistant.host import worker

    build = worker.build_assistant_assembly

    async def assembly(*args, **kwargs):
        transport = kwargs["session_transport"]

        async def interrupted(operation, session_id, arguments):
            if operation != SEND_MESSAGE:
                return await transport(operation, session_id, arguments)
            marker = root / f"send-crashed-{when}"
            if not marker.exists() and when == "before":
                marker.touch()
                os._exit(1)
            result = await transport(operation, session_id, arguments)
            if not marker.exists() and when == "after":
                marker.touch()
                os._exit(1)
            return result

        kwargs["session_transport"] = interrupted
        return await build(*args, **kwargs)

    worker.build_assistant_assembly = assembly
    return config_for(root)
