"""On-demand editing of the Bot's existing role and agenda files."""
import asyncio

from pydantic import ValidationError

from konden.assistant.proactive_records import ProactiveRecords, RecordUpdate
from konden.assistant.toolsets import LoadedTool, ToolsetDescriptor

TOOLSET = "builtin:proactive"
READ = "read_proactive_records"
UPDATE = "update_proactive_record"
TOOLS = (READ, UPDATE)
SCHEMAS = [
    {"name": READ, "description": "读取你的职责与议程完整正文、文件位置和当前版本。主线与子任务共用；notes 中的资料另用文件工具按需读取。",
     "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": UPDATE, "description": "更新职责（role）或议程（agenda），提交最近读到的版本和整理后的完整正文。职责区分用户要求、你的判断与依据；用户纠正优先。议程记录具体事项及实际安排的提醒或订阅标识，文件文字不自动创建安排。正文已变化时返回最新内容，先核对再修改。知识笔记使用 notes 文件夹，长期要求使用记忆工具。",
     "parameters": RecordUpdate.model_json_schema()},
]


class ProactiveToolsetProvider:
    def __init__(self, records: ProactiveRecords):
        self.records = records

    def descriptors(self):
        return (ToolsetDescriptor(TOOLSET, "职责与跟进：读取、更新你的职责和议程记录，保留用户纠正与协作更新。"),)

    def handles(self, toolset_id):
        return toolset_id == TOOLSET

    def _execute(self, name):
        async def execute(arguments):
            if name == READ:
                if arguments:
                    return {"ok": False, "code": "INVALID_ARGUMENT", "error": "read_proactive_records 不接受参数。"}
                return {"ok": True, "code": "RECORDS_READ", "data": await asyncio.to_thread(self.records.all)}
            try:
                change = RecordUpdate.model_validate(arguments)
            except ValidationError as error:
                return {"ok": False, "code": "INVALID_ARGUMENT", "error": str(error)}
            return await asyncio.to_thread(self.records.update, change)
        return execute

    async def load(self, toolset_id, revision):
        return tuple(LoadedTool(**schema, execute=self._execute(schema["name"])) for schema in SCHEMAS)

    def restore(self, toolset_id, revision, tools):
        return tuple(LoadedTool(tool.name, tool.description, dict(tool.parameters), self._execute(tool.name),
                                tool.provider_data) for tool in tools)
