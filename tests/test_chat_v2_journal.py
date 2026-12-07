import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
import sqlite3
import stat

from bot.conversation.journal import Journal


def test_journal_persists_the_directed_turn_and_deduplicates_on_reopen(tmp_path):
    path = tmp_path / "private" / "journal.sqlite3"
    received_at = datetime(2026, 12, 7, 18, 22, tzinfo=timezone(timedelta(hours=-3)))
    payload = {
        "channel_id": 2**63 + 3,
        "message_id": 2**63 + 5,
        "speaker": "p_abcdef012345",
        "input_text": "cadê o som? 🎵",
        "attachment_count": 2,
        "outcome": "reply",
        "output_text": "tá saindo por aí?",
        "received_at": received_at,
    }

    assert asyncio.run(Journal(path).record(**payload))
    reopened = Journal(path)
    assert not asyncio.run(reopened.record(**{**payload, "output_text": "não sobrescrever"}))

    with closing(sqlite3.connect(path)) as db:
        row = db.execute(
            "SELECT message_id, channel_id, speaker, input_text, attachment_count, "
            "outcome, output_text, received_at, recorded_at FROM conversation_interactions"
        ).fetchall()
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)

    assert len(row) == 1
    assert row[0][:-1] == (
        str(payload["message_id"]), str(payload["channel_id"]), payload["speaker"],
        payload["input_text"], 2, "reply", payload["output_text"], "2026-12-07T21:22:00.000000+00:00",
    )
    assert datetime.fromisoformat(row[0][-1]).utcoffset() == timedelta(0)
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_journal_concurrent_records_and_replays_are_atomic(tmp_path):
    path = tmp_path / "journal.sqlite3"
    journals = (Journal(path), Journal(path))

    async def record_many():
        return await asyncio.gather(*(
            journals[repeat].record(
                channel_id=1 + index % 3,
                message_id=index,
                speaker=f"p_{index:012x}",
                input_text=f"teste {index}",
                attachment_count=0,
                outcome="error",
            )
            for repeat in range(2)
            for index in range(16)
        ))

    assert sum(asyncio.run(record_many())) == 16
    with closing(sqlite3.connect(path)) as db:
        total, channels, errors, null_outputs = db.execute(
            "SELECT COUNT(*), COUNT(DISTINCT channel_id), "
            "SUM(outcome = 'error'), SUM(output_text IS NULL) FROM conversation_interactions"
        ).fetchone()
        assert (total, channels, errors, null_outputs) == (16, 3, 16, 16)


def test_existing_journal_permissions_are_tightened(tmp_path):
    path = tmp_path / "journal.sqlite3"
    path.touch()
    if os.name == "posix":
        path.chmod(0o644)
    Journal(path)
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
