"""File identity shared by workspace previews and reported edits."""
import hashlib
import os
from pathlib import Path
import stat


def file_version(info: os.stat_result) -> str:
    # Atomic replacement can preserve both size and timestamps.
    return f'"{info.st_ino:x}-{info.st_mtime_ns:x}-{info.st_size:x}"'


def verified_edits(root: Path, directory: Path, edits: dict[str, tuple[int, bytes]]) -> dict[str, str]:
    """Only retain the version of regular workspace files matching a reported full edit."""
    root = root.resolve()
    versions = {}
    for path, (size, digest) in edits.items():
        target = directory / path
        if not target.is_relative_to(root) or ".." in target.parts or "\x00" in path:
            continue
        relative = target.relative_to(root)
        if os.name == "nt" and os.path.isreserved(relative):
            continue
        try:
            if target.resolve(strict=True) != target:
                continue
            info = target.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                continue
            with target.open("rb") as source:
                if hashlib.sha256(source.read(size + 1)).digest() != digest:
                    continue
                if file_version(os.fstat(source.fileno())) == file_version(info):
                    versions[relative.as_posix()] = file_version(info)
        except OSError:
            # A reported edit may be inaccessible or already removed.
            continue
    return versions
