from __future__ import annotations

import unittest

from konden.assistant.delivery import PreviewEmitter


class AssistantDeliveryTest(unittest.IsolatedAsyncioTestCase):
    SESSION_ID = "deliver-session"

    async def test_thinking_is_a_parallel_stream_and_survives_preview_abort(self):
        previews = []
        thoughts = []
        preview = PreviewEmitter(
            lambda *values: previews.append(values),
            thinking_sink=lambda *values: thoughts.append(values),
        )

        await preview.start(self.SESSION_ID, "output-1")
        await preview.start_thinking(self.SESSION_ID, "output-1")
        await preview.append_thinking(self.SESSION_ID, "output-1", "想")
        await preview.abort(self.SESSION_ID)
        await preview.finish_thinking(self.SESSION_ID, "output-1")

        self.assertEqual(
            thoughts,
            [
                (self.SESSION_ID, "started", "output-1", None),
                (self.SESSION_ID, "delta", "output-1", "想"),
                (self.SESSION_ID, "finished", "output-1", None),
            ],
        )
        self.assertEqual(previews[-1], (self.SESSION_ID, "aborted", "output-1", None))
