from inspect import isawaitable

from konden.runtime import ToolBinding

OUTPUT_TOOL = "record_test_output"


def output_bindings(sink):
    async def record(context, arguments):
        text = arguments["text"]
        result = sink(context.session_id, arguments["output_id"], text)
        if isawaitable(result):
            await result
        return {"ok": True, "code": "RECORDED", "data": {"text": text}}

    return {OUTPUT_TOOL: ToolBinding(record, decision_on_outcome=False)}
