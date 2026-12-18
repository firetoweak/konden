"""Declarative, source-agnostic field matching for external event subscriptions."""
from __future__ import annotations

from collections.abc import Mapping

from .types import ExternalEvent


def _scalar_matches(actual: object, expected: object) -> bool:
    if expected is None:
        return True
    if isinstance(expected, list):
        if not expected:
            return True
        return any(_scalar_matches(actual, item) for item in expected)
    if type(expected) is str:
        if type(actual) is not str:
            return False
        want = expected.lower()
        got = actual.lower()
        if want.startswith("@"):
            return got.endswith(want)
        return got == want
    return actual == expected


def matches_filters(event: ExternalEvent, filters: Mapping[str, object]) -> bool:
    """Deterministically match an ExternalEvent against declarative subscription filters."""
    for key, expected in filters.items():
        if key == "repo":
            # GitHub subscriptions scope by source_key = github:owner/repo.
            continue
        if key == "kinds":
            if expected and event.kind not in expected:
                return False
            continue
        if key == "author" and event.source == "github" and event.kind.startswith("main_ci_"):
            continue
        if expected is None or expected == "" or expected == []:
            continue
        actual = event.fields.get(key)
        if not _scalar_matches(actual, expected):
            return False
    return True
