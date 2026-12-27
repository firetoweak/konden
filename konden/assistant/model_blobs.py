"""Content-addressed JSON blocks for session data and trace archives."""
from hashlib import sha256
from itertools import batched
import json
import sqlite3
import zlib


def canonical_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def put_blobs(db: sqlite3.Connection, values: dict[str, bytes]) -> None:
    for keys in batched(values, 500, strict=False):
        query = "SELECT sha256 FROM blobs WHERE sha256 IN (" + ",".join("?" * len(keys)) + ")"
        existing = {row[0] for row in db.execute(query, keys)}
        db.executemany(
            "INSERT INTO blobs VALUES (?, ?) ON CONFLICT(sha256) DO NOTHING",
            ((key, zlib.compress(values[key])) for key in keys if key not in existing),
        )


def read_blobs(db: sqlite3.Connection, refs: set[str], label: str) -> dict[str, object]:
    result = {}
    for keys in batched(refs, 500, strict=False):
        query = "SELECT sha256, data FROM blobs WHERE sha256 IN (" + ",".join("?" * len(keys)) + ")"
        for key, data in db.execute(query, keys):
            raw = zlib.decompress(data)
            if sha256(raw).hexdigest() != key:
                raise ValueError(f"corrupt {label} blobs")
            result[key] = json.loads(raw)
    if len(result) != len(refs):
        raise ValueError(f"incomplete {label} blobs")
    return result
