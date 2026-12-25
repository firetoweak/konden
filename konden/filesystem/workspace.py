from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class FileWorkspace:
    """A task's default working directory; not a filesystem permission boundary."""

    task_root: Path

    def __post_init__(self) -> None:
        resolved = self.task_root.resolve()
        if not resolved.is_dir():
            raise ValueError(f"工作目录不是已存在的目录: {resolved}")
        object.__setattr__(self, "task_root", resolved)


class EnvironmentInputError(ValueError):
    code = "ENVIRONMENT_INPUT_ERROR"


class InvalidEnvironmentPath(EnvironmentInputError):
    code = "INVALID_ENVIRONMENT_PATH"


class EnvironmentPermissionDenied(EnvironmentInputError):
    code = "ENVIRONMENT_PERMISSION_DENIED"

    def __init__(self, path: str, access: str) -> None:
        super().__init__(f"path 不在可{'写入' if access == 'write' else '访问'}范围内: {path}")


@dataclass(frozen=True, slots=True)
class ResolvedEnvironmentPath:
    native_path: Path
    display_path: str


@dataclass(frozen=True, slots=True)
class FileAccess:
    cwd: Path
    read_only_roots: tuple[Path, ...] = ()

    def __post_init__(self) -> None:
        resolved_cwd = self.cwd.resolve()
        if not resolved_cwd.is_dir():
            raise ValueError(f"工作目录不是已存在的目录: {resolved_cwd}")
        roots = tuple(dict.fromkeys(root.resolve() for root in self.read_only_roots))
        for root in roots:
            if not root.is_dir():
                raise ValueError(f"只读目录不是已存在的目录: {root}")
        object.__setattr__(self, "cwd", resolved_cwd)
        object.__setattr__(self, "read_only_roots", roots)

    @property
    def resolver(self) -> WorkspacePathResolver:
        return WorkspacePathResolver(self)


class WorkspacePathResolver:
    def __init__(self, binding: FileAccess) -> None:
        self.binding = binding

    def resolve(
        self,
        raw_path: str,
        *,
        access: str = "read",
    ) -> ResolvedEnvironmentPath:
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise InvalidEnvironmentPath("path 不能为空")
        if "\x00" in raw_path:
            raise InvalidEnvironmentPath("path 不能包含 NUL")
        candidate = Path(raw_path)
        if candidate.drive and not candidate.is_absolute():
            raise InvalidEnvironmentPath("请使用完整的绝对路径或相对工作目录的路径")
        resolved = (
            candidate.resolve()
            if candidate.is_absolute()
            else (self.binding.cwd / candidate).resolve()
        )
        if access == "write" and any(
            resolved.is_relative_to(root) for root in self.binding.read_only_roots
        ):
            raise EnvironmentPermissionDenied(raw_path, access)
        return ResolvedEnvironmentPath(
            native_path=resolved,
            display_path=self.display_path(resolved),
        )

    def display_path(self, resolved: Path) -> str:
        """Paths inside cwd stay relative; anything outside uses native absolute paths."""
        if resolved.is_relative_to(self.binding.cwd):
            return resolved.relative_to(self.binding.cwd).as_posix() or "."
        return str(resolved)
