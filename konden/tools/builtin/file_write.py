from __future__ import annotations

from pydantic import BaseModel, Field

from konden.filesystem import FileAccess, replace_text
from konden.filesystem.workspace import EnvironmentInputError
from konden.tools.results import environment_error, file_error_message
from konden.tools.spec import PydanticParameters, ToolSpec

APPLY_PATCH_DESCRIPTION = """
同一文件的一处或多处修改合成一次调用。按 edits 顺序替换，后项匹配前项替换后的内容。任一项匹配失败则整批不写入，failed_edit 从 1 起，修正后重提整批。成功时 counts 按顺序给出各项匹配数。
默认精确且唯一匹配，重复时扩大上下文。近似匹配只提示原文，不自动修改。新建或整体覆盖用 write_file。
""".strip()


class TextEdit(BaseModel):
    old_block: str = Field(min_length=1, description="精确原文，保留实际换行")
    new_block: str = Field(description="替换后的文本，可为空")
    replace_all: bool = Field(default=False, description="仅在该项要替换全部匹配时设为 true")


class ApplyPatchInput(BaseModel):
    path: str = Field(description="要修改的文本文件路径")
    edits: list[TextEdit] = Field(min_length=1)


def create_file_write_specs(binding: FileAccess) -> list[ToolSpec]:
    resolver = binding.resolver

    async def apply_patch(raw: ApplyPatchInput):
        try:
            resolved = resolver.resolve(raw.path, access="write")
        except EnvironmentInputError as exc:
            return environment_error(exc)
        except OSError as exc:
            return {"ok": False, "code": "FILE_IO_FAILED", "error": file_error_message(exc), "path": raw.path}
        try:
            edits = [(e.old_block, e.new_block, e.replace_all) for e in raw.edits]
            result = await replace_text(resolved.native_path, edits)
        except UnicodeDecodeError:
            return {"ok": False, "code": "NOT_A_TEXT_FILE", "path": resolved.display_path}
        except OSError as exc:
            return _file_io_error(resolved.display_path, exc)
        path = resolved.display_path
        for candidate in result.get("candidates", []):
            candidate["path"] = path
        if result["code"] == "FUZZY_MATCH_ONLY":
            result["candidate"] = result.pop("candidates")[0]
        return {**result, "path": path}

    return [
        ToolSpec(
            name="apply_patch",
            description=APPLY_PATCH_DESCRIPTION,
            parameters=PydanticParameters(ApplyPatchInput),
            handler=apply_patch,
        ),
    ]


def _file_io_error(relative_path: str, exc: OSError):
    return {
        "ok": False,
        "code": "FILE_IO_FAILED",
        "error": file_error_message(exc),
        "path": relative_path,
    }
