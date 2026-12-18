"""Localhost push token for external scripts, webhooks, and standalone daemons."""
from __future__ import annotations

import hmac
import os
from pathlib import Path
import secrets

PUSH_KEY_FILENAME = "event_push_token"


class PushTokenStore:
    """Generate and persist one local-only bearer token inside Konden's state root."""

    def __init__(self, state_root: Path) -> None:
        self.path = state_root / PUSH_KEY_FILENAME
        state_root.mkdir(parents=True, exist_ok=True)
        self._token = self._load_or_create()

    @property
    def token(self) -> str:
        return self._token

    def verify(self, candidate: str | None) -> bool:
        if not candidate:
            return False
        return hmac.compare_digest(self._token, candidate)

    def _load_or_create(self) -> str:
        if self.path.is_file():
            existing = self.path.read_text(encoding="utf-8").strip()
            if len(existing) >= 32:
                return existing
        token = secrets.token_hex(32)
        self.path.write_text(token + "\n", encoding="utf-8")
        if os.name != "nt":
            self.path.chmod(0o600)
        return token
