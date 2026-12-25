"""Working-directory path resolution and text file access."""
from .text import read_text, replace_text, write_text
from .workspace import (
    EnvironmentInputError,
    EnvironmentPermissionDenied,
    FileAccess,
    FileWorkspace,
    InvalidEnvironmentPath,
    ResolvedEnvironmentPath,
    WorkspacePathResolver,
)

__all__ = [
    "EnvironmentInputError",
    "EnvironmentPermissionDenied",
    "FileAccess",
    "FileWorkspace",
    "InvalidEnvironmentPath",
    "ResolvedEnvironmentPath",
    "WorkspacePathResolver",
    "read_text",
    "replace_text",
    "write_text",
]
