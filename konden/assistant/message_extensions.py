"""Session-owned, immutable model extension data shared by decisions and traces."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3

from konden.assistant.model_blobs import canonical_bytes, put_blobs, read_blobs


class ExtensionStore:
    def __init__(self, session_dir: Path):
        self.path = session_dir.resolve() / "artifacts" / "extensions.sqlite"

    def save(self, values: dict[str, bytes]) -> None:
        if not values:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS blobs (sha256 TEXT PRIMARY KEY, data BLOB NOT NULL) WITHOUT ROWID")
            put_blobs(db, values)

    def load(self, refs: set[str]) -> dict[str, object]:
        if not refs:
            return {}
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True)) as db:
            return read_blobs(db, refs, "message extension")


def reference(extensions: dict, values: dict[str, bytes]) -> str:
    raw = canonical_bytes(extensions)
    key = sha256(raw).hexdigest()
    values[key] = raw
    return key


def pack_message(message, values):
    # Only assistant messages have provider extensions. A pair cannot collide with a legacy message object.
    if message["role"] != "assistant":
        return message
    base = {"role", "content", "tool_calls"}
    extensions = {k: v for k, v in message.items() if k not in base}
    if not extensions:
        return message
    return [{k: v for k, v in message.items() if k in base}, reference(extensions, values)]


def unpack_messages(messages, store):
    extensions = store.load({m[1] for m in messages if isinstance(m, list)})
    return [{**extensions[m[1]], **m[0]} if isinstance(m, list) else m for m in messages]
