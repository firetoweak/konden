from __future__ import annotations

import asyncio
from collections import OrderedDict
from hashlib import sha256
from itertools import batched
import os
from pathlib import Path
from uuid import uuid4

from konden.assistant.attachments import AttachmentStore
from konden.assistant.runner import SessionNotFoundError
from konden.assistant.workspaces import directory_binding, directory_reference
from konden.runtime import CanonicalState, Event, SqliteJournal, StateProjector, utc_now
from konden.runtime.events import (
    DeliveryIdentity,
    DomainFactCommitted,
    EventDraft,
)

_CACHE_LIMIT = 16


def _remember(cache, key, value):
    cache[key] = value
    cache.move_to_end(key)
    if len(cache) > _CACHE_LIMIT:
        cache.popitem(last=False)
    return value


def journal_path(root: Path, session_id: str) -> Path:
    if type(session_id) is not str or not session_id:
        raise ValueError("Session identity must be a nonempty string")
    key = sha256(session_id.encode("utf-8")).hexdigest()
    return root / key / "journal.sqlite"


class SessionStore:
    """Session directories and reusable Journal reads; projections are disposable."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._readers: OrderedDict[Path, SqliteJournal] = OrderedDict()
        self._identities: dict[Path, str] = {}
        self._projections: OrderedDict[str, tuple[tuple[Event, ...], CanonicalState, StateProjector]] = OrderedDict()

    def path(self, session_id: str) -> Path:
        return journal_path(self.root, session_id)

    async def bound_directory(self, events: tuple[Event, ...]) -> Path | None:
        reference = directory_reference(events)
        if reference is None:
            return None
        kind, path = reference
        home = self.root.parent
        if kind == "home_relative":
            return home / path
        if kind == "absolute" or not self.path("self").exists():
            return path

        # Older journals stored only absolute paths. Only self has a fixed,
        # non-user-selectable directory from which to identify the original home.
        anchor = directory_reference(await self.journal("self").snapshot("self"))
        suffix = Path("state") / "delegates" / self.path("self").parent.name
        if anchor and anchor[0] == "directory" and anchor[1].parts[-3:] == suffix.parts:
            original = anchor[1].parents[2]
            if path.is_relative_to(original):
                return home / path.relative_to(original)
        return path

    def require(self, session_id: str) -> Path:
        path = self.path(session_id)
        if not path.parent.exists():
            raise SessionNotFoundError(session_id)
        if not path.is_file():
            raise ValueError(f"Session Journal missing: {path}")
        return path

    def journal(self, session_id: str) -> SqliteJournal:
        return self._reader(self.require(session_id))

    def _reader(self, path: Path) -> SqliteJournal:
        journal = self._readers.get(path)
        if journal is None:
            journal = SqliteJournal(path)
        return _remember(self._readers, path, journal)

    async def _open(self, path):
        journal = self._readers.get(path)
        if journal is None:
            journal = await asyncio.to_thread(SqliteJournal, path)
            _remember(self._readers, path, journal)
        identity = await journal.session_identity()
        if self.path(identity) != path:
            raise ValueError("Session Journal identity mismatch")
        self._identities[path] = identity
        return identity, journal

    async def scan(self, include, *, takeover=False):
        """Read independent journals in bounded batches, in directory order."""
        async def read(path):
            known = self._identities.get(path)
            if known is not None and not include(known):
                return None
            identity, journal = await self._open(path)
            if known is None and not include(identity):
                return None
            events = await (journal.prepare_recovery(identity) if takeover else journal.snapshot(identity))
            return identity, events

        for batch in batched(self.journals(), 8, strict=False):
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(read(path)) for path in batch]
            for task in tasks:
                if task.result() is not None:
                    yield task.result()

    async def identities(self) -> tuple[str, ...]:
        paths = self.journals()
        for path in paths:
            if path not in self._identities:
                await self._open(path)
        return tuple(self._identities[path] for path in paths)

    async def projected(self, session_id: str) -> tuple[tuple[Event, ...], CanonicalState]:
        events = await self.journal(session_id).snapshot(session_id)
        return events, self.project(session_id, events)

    def project(self, session_id, events):
        cached = self._projections.get(session_id)
        if cached is not None and cached[0] is events:
            self._projections.move_to_end(session_id)
            return cached[1]
        projector = cached[2] if cached else StateProjector()
        state = projector.project(session_id, events).state
        _remember(self._projections, session_id, (events, state, projector))
        return state

    def journals(self) -> tuple[Path, ...]:
        paths: list[Path] = []
        with os.scandir(self.root) as entries:
            for entry in entries:
                if len(entry.name) != 64 or not entry.is_dir() or any(
                    char not in "0123456789abcdef" for char in entry.name
                ):
                    continue
                journal = Path(entry.path) / "journal.sqlite"
                if not journal.is_file():
                    raise ValueError(f"Session Journal missing: {journal}")
                paths.append(journal)
        return tuple(sorted(paths))

    async def create(
        self,
        session_id: str,
        *,
        directory: Path | None = None,
        initial_fact: dict | None = None,
        additional_facts: tuple[dict, ...] = (),
        materials: tuple[AttachmentStore, tuple[str, ...]] | None = None,
    ) -> None:
        path = self.path(session_id)
        if path.parent.exists():
            raise ValueError(f"Session 已存在: {session_id}")
        staging = self.root / f".creating-{uuid4().hex}"
        staging.mkdir()
        journal = SqliteJournal(staging / "journal.sqlite")
        await journal.create_session(session_id)
        if directory is not None:
            await journal.accept_delivery(
                EventDraft(
                    event_id=f"event_{uuid4().hex}",
                    session_id=session_id,
                    payload=directory_binding(directory, home=self.root.parent),
                    occurred_at=utc_now(),
                    delivery=DeliveryIdentity("workspace", uuid4().hex),
                )
            )
        facts = (() if initial_fact is None else (initial_fact,)) + additional_facts
        for index, initial_fact in enumerate(facts):
            refs = ()
            if index == 0 and materials:
                refs = await asyncio.to_thread(AttachmentStore(staging / ".attachments").import_refs, *materials)
            await journal.accept_delivery(
                EventDraft(
                    event_id=f"event_{uuid4().hex}",
                    session_id=session_id,
                    payload=DomainFactCommitted(
                        initial_fact["fact_type"],
                        initial_fact["data"],
                        requests_decision=initial_fact["requests_decision"],
                    ),
                    occurred_at=utc_now(),
                    causation_id=initial_fact.get("causation_id"),
                    artifact_refs=refs,
                    delivery=DeliveryIdentity(
                        initial_fact["source"], initial_fact["delivery_id"]
                    ),
                )
            )
        for attempt in range(10):
            try:
                staging.rename(path.parent)
                self._identities[path] = session_id
                return
            except PermissionError as error:
                # Windows denies a directory rename while a reader holds a file
                # inside it without delete sharing, even after our writes closed.
                if os.name != "nt" or error.winerror != 5 or attempt == 9:
                    raise
                await asyncio.sleep(0.05)
