"""Local transcript journal for the explicitly enabled staging pilot."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import stat
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversation_interactions (
    message_id TEXT PRIMARY KEY NOT NULL,
    channel_id TEXT NOT NULL,
    speaker TEXT NOT NULL,
    input_text TEXT NOT NULL,
    attachment_count INTEGER NOT NULL CHECK (attachment_count >= 0),
    outcome TEXT NOT NULL,
    output_text TEXT,
    received_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS conversation_interactions_channel_time
    ON conversation_interactions(channel_id, received_at, message_id);
"""


def _utc_timestamp(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("journal timestamps must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


class Journal:
    """Persist one row per directed message, without adding it back to the prompt."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Never open an unexpected target, and tighten permissions on an existing
        # regular journal before SQLite can touch it.
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("journal path must be a regular file")
            if os.name == "posix":
                os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=3.0)

    def _insert(self, row: tuple) -> bool:
        with closing(self._connect()) as db, db:
            saved = db.execute(
                """
                INSERT INTO conversation_interactions (
                    message_id, channel_id, speaker, input_text, attachment_count,
                    outcome, output_text, received_at, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(message_id) DO NOTHING
                """,
                row,
            )
            return saved.rowcount == 1

    async def record(
        self,
        *,
        channel_id: int | str,
        message_id: int | str,
        speaker: str,
        input_text: str,
        attachment_count: int,
        outcome: str,
        output_text: str | None = None,
        received_at: datetime | None = None,
    ) -> bool:
        """Write an interaction, returning False when the message was already recorded."""
        now = datetime.now(timezone.utc)
        row = (
            str(message_id), str(channel_id), speaker, input_text, attachment_count,
            outcome, output_text, _utc_timestamp(received_at or now), _utc_timestamp(now),
        )
        return await asyncio.to_thread(self._insert, row)
