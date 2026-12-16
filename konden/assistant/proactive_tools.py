"""Reading and editing of the Bot's existing role and agenda files."""
import asyncio

from pydantic import ValidationError

from konden.assistant.proactive_records import ProactiveRecords, RecordUpdate
from konden.assistant.toolsets import LoadedTool
from konden.tools.spec import PydanticParameters

TOOLSET = "builtin:proactive"
READ = "read_proactive_records"
UPDATE = "update_proactive_record"
SCHEMAS = [
    {"name": READ, "description": "读取你的职责与议程完整正文、文件位置和当前版本。每个会话有自己的记录，共用项目目录也不会共用议程。notes 中的资料另用文件工具按需读取。",
     "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": UPDATE, "description": "更新职责（role）或议程（agenda），提交最近读到的版本和整理后的完整正文。职责区分用户要求、你的判断与依据；用户纠正优先。议程记录具体事项及实际安排的提醒或订阅标识，文件文字不自动创建安排。正文已变化时返回最新内容，先核对再修改。知识笔记使用 notes 文件夹，长期要求使用记忆工具。",
     "parameters": PydanticParameters(RecordUpdate).schema()},
]


def tools(records: ProactiveRecords):
    def execute_tool(name):
        async def execute(arguments):
            if name == READ:
                if arguments:
                    return {"ok": False, "code": "INVALID_ARGUMENT", "error": "read_proactive_records 不接受参数。"}
                return {"ok": True, "code": "RECORDS_READ", "data": await asyncio.to_thread(records.all)}
            try:
                change = RecordUpdate.model_validate(arguments)
            except ValidationError as error:
                return {"ok": False, "code": "INVALID_ARGUMENT", "error": str(error)}
            return await asyncio.to_thread(records.update, change)
        return execute

    return tuple(LoadedTool(**schema, execute=execute_tool(schema["name"])) for schema in SCHEMAS)
