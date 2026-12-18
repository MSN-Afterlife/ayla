import random
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from bot.config import Settings
from bot.services.profile_background_storage import ProfileBackgroundStorage


@dataclass(frozen=True)
class LevelProfile:
    user_id: int
    user_name: str
    xp: int
    level: int
    current_level_xp: int
    next_level_xp: int
    rank: int
    message_count: int = 0


@dataclass(frozen=True)
class ProfileCustomization:
    background_url: str | None = None
    background_mode: str = "cover"
    about: str | None = None


class LevelService:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._database_path = Path(settings.levels_database_path)
        self._database_path.parent.mkdir(parents=True, exist_ok=True)
        self._background_storage = ProfileBackgroundStorage(settings.profile_background_storage_path)
        self._initialize()

    def add_message_xp(self, guild_id: int, user_id: int, user_name: str, *, award_global: bool = True) -> tuple[LevelProfile | None, LevelProfile] | None:
        now = int(time.time())

        with closing(self._connect()) as connection:
            cooldown = connection.execute(
                "SELECT last_xp_at FROM xp_cooldowns WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            ).fetchone()

            if cooldown and now - int(cooldown["last_xp_at"]) < self._settings.levels_cooldown_seconds:
                return None

            xp_gain = random.randint(self._settings.levels_xp_min, self._settings.levels_xp_max)
            connection.execute(
                """
                INSERT INTO xp_cooldowns (guild_id, user_id, last_xp_at)
                VALUES (?, ?, ?)
                ON CONFLICT(guild_id, user_id) DO UPDATE SET last_xp_at = excluded.last_xp_at
                """,
                (guild_id, user_id, now),
            )
            if award_global:
                self._add_xp(connection, "global_levels", user_id, None, user_name, xp_gain)
            self._add_xp(connection, "guild_levels", user_id, guild_id, user_name, xp_gain)
            connection.commit()

        return (
            self.get_global_profile(user_id, user_name) if award_global else None,
            self.get_guild_profile(guild_id, user_id, user_name),
        )

    def add_xp(self, guild_id: int, user_id: int, user_name: str, amount: int, *, award_global: bool = True) -> tuple[LevelProfile | None, LevelProfile]:
        if amount <= 0:
            raise ValueError("A quantidade de XP precisa ser maior que zero.")

        with closing(self._connect()) as connection:
            if award_global:
                self._add_admin_xp(connection, "global_levels", user_id, None, user_name, amount)
            self._add_admin_xp(connection, "guild_levels", user_id, guild_id, user_name, amount)
            connection.commit()

        return (
            self.get_global_profile(user_id, user_name) if award_global else None,
            self.get_guild_profile(guild_id, user_id, user_name),
        )

    def get_global_profile(self, user_id: int, user_name: str) -> LevelProfile:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT user_id, user_name, xp, message_count FROM global_levels WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            rank = self._rank(connection, "global_levels", user_id)

        return self._profile_from_row(row, user_id, user_name, rank)

    def get_guild_profile(self, guild_id: int, user_id: int, user_name: str) -> LevelProfile:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT user_id, user_name, xp, message_count FROM guild_levels WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            ).fetchone()
            rank = self._rank(connection, "guild_levels", user_id, guild_id)

        return self._profile_from_row(row, user_id, user_name, rank)

    def get_global_leaderboard(self, limit: int = 10) -> list[LevelProfile]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT user_id, user_name, xp, message_count FROM global_levels ORDER BY xp DESC, user_id ASC LIMIT ?",
                (limit,),
            ).fetchall()

        return [self._profile_from_row(row, row["user_id"], row["user_name"], index + 1) for index, row in enumerate(rows)]

    def get_guild_leaderboard(self, guild_id: int, limit: int = 10) -> list[LevelProfile]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT user_id, user_name, xp, message_count
                FROM guild_levels
                WHERE guild_id = ?
                ORDER BY xp DESC, user_id ASC
                LIMIT ?
                """,
                (guild_id, limit),
            ).fetchall()

        return [self._profile_from_row(row, row["user_id"], row["user_name"], index + 1) for index, row in enumerate(rows)]

    def get_profile_customization(self, user_id: int) -> ProfileCustomization:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT background_url, background_mode, about FROM profile_backgrounds WHERE user_id = ?",
                (user_id,),
            ).fetchone()

        if not row:
            return ProfileCustomization()

        return ProfileCustomization(
            background_url=row["background_url"],
            background_mode=row["background_mode"] or "cover",
            about=row["about"],
        )

    def get_profile_background(self, user_id: int) -> str | None:
        return self.get_profile_customization(user_id).background_url

    def set_profile_background(self, user_id: int, background_url: str) -> None:
        now = int(time.time())
        with closing(self._connect()) as connection:
            connection.execute(
                """
                INSERT INTO profile_backgrounds (user_id, background_url, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    background_url = excluded.background_url,
                    updated_at = excluded.updated_at
                """,
                (user_id, background_url, now),
            )
            connection.commit()

    async def save_profile_background_from_url(self, user_id: int, url: str) -> None:
        stored_path = await self._background_storage.download(user_id, url)
        previous = self.get_profile_background(user_id)
        try:
            self.set_profile_background(user_id, stored_path)
        except Exception:
            Path(stored_path).unlink(missing_ok=True)
            raise
        self._remove_stored_background(previous, stored_path)

    def set_profile_background_mode(self, user_id: int, background_mode: str) -> None:
        now = int(time.time())
        with closing(self._connect()) as connection:
            connection.execute(
                """
                INSERT INTO profile_backgrounds (user_id, background_url, background_mode, updated_at)
                VALUES (?, COALESCE((SELECT background_url FROM profile_backgrounds WHERE user_id = ?), ''), ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    background_mode = excluded.background_mode,
                    updated_at = excluded.updated_at
                """,
                (user_id, user_id, background_mode, now),
            )
            connection.commit()

    def set_profile_about(self, user_id: int, about: str) -> None:
        now = int(time.time())
        with closing(self._connect()) as connection:
            connection.execute(
                """
                INSERT INTO profile_backgrounds (user_id, background_url, about, updated_at)
                VALUES (?, COALESCE((SELECT background_url FROM profile_backgrounds WHERE user_id = ?), ''), ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    about = excluded.about,
                    updated_at = excluded.updated_at
                """,
                (user_id, user_id, about, now),
            )
            connection.commit()

    def clear_profile_background(self, user_id: int) -> None:
        now = int(time.time())
        previous = self.get_profile_background(user_id)
        with closing(self._connect()) as connection:
            connection.execute(
                """
                INSERT INTO profile_backgrounds (user_id, background_url, updated_at)
                VALUES (?, '', ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    background_url = '',
                    updated_at = excluded.updated_at
                """,
                (user_id, now),
            )
            connection.commit()
        self._remove_stored_background(previous)

    def _remove_stored_background(self, path: str | None, replacement: str | None = None) -> None:
        if not path or path == replacement:
            return
        candidate = Path(path)
        try:
            candidate.resolve().relative_to(self._background_storage.directory)
        except (OSError, ValueError):
            return
        candidate.unlink(missing_ok=True)

    def _initialize(self) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS global_levels (
                    user_id INTEGER PRIMARY KEY,
                    user_name TEXT NOT NULL,
                    xp INTEGER NOT NULL DEFAULT 0,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS guild_levels (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL,
                    xp INTEGER NOT NULL DEFAULT 0,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS xp_cooldowns (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    last_xp_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS profile_backgrounds (
                    user_id INTEGER PRIMARY KEY,
                    background_url TEXT NOT NULL,
                    background_mode TEXT NOT NULL DEFAULT 'cover',
                    about TEXT,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            self._ensure_column(connection, "global_levels", "message_count", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(connection, "guild_levels", "message_count", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(connection, "profile_backgrounds", "background_mode", "TEXT NOT NULL DEFAULT 'cover'")
            self._ensure_column(connection, "profile_backgrounds", "about", "TEXT")
            connection.commit()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._database_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _ensure_column(self, connection: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in columns:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def _add_xp(
        self,
        connection: sqlite3.Connection,
        table: str,
        user_id: int,
        guild_id: int | None,
        user_name: str,
        xp_gain: int,
    ) -> None:
        now = int(time.time())

        if table == "global_levels":
            connection.execute(
                """
                INSERT INTO global_levels (user_id, user_name, xp, message_count, updated_at)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    user_name = excluded.user_name,
                    xp = global_levels.xp + excluded.xp,
                    message_count = global_levels.message_count + 1,
                    updated_at = excluded.updated_at
                """,
                (user_id, user_name, xp_gain, now),
            )
            return

        connection.execute(
            """
            INSERT INTO guild_levels (guild_id, user_id, user_name, xp, message_count, updated_at)
            VALUES (?, ?, ?, ?, 1, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                user_name = excluded.user_name,
                xp = guild_levels.xp + excluded.xp,
                message_count = guild_levels.message_count + 1,
                updated_at = excluded.updated_at
            """,
            (guild_id, user_id, user_name, xp_gain, now),
        )

    def _add_admin_xp(
        self,
        connection: sqlite3.Connection,
        table: str,
        user_id: int,
        guild_id: int | None,
        user_name: str,
        xp_gain: int,
    ) -> None:
        now = int(time.time())

        if table == "global_levels":
            connection.execute(
                """
                INSERT INTO global_levels (user_id, user_name, xp, message_count, updated_at)
                VALUES (?, ?, ?, 0, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    user_name = excluded.user_name,
                    xp = global_levels.xp + excluded.xp,
                    updated_at = excluded.updated_at
                """,
                (user_id, user_name, xp_gain, now),
            )
            return

        connection.execute(
            """
            INSERT INTO guild_levels (guild_id, user_id, user_name, xp, message_count, updated_at)
            VALUES (?, ?, ?, ?, 0, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                user_name = excluded.user_name,
                xp = guild_levels.xp + excluded.xp,
                updated_at = excluded.updated_at
            """,
            (guild_id, user_id, user_name, xp_gain, now),
        )

    def _rank(self, connection: sqlite3.Connection, table: str, user_id: int, guild_id: int | None = None) -> int:
        if table == "global_levels":
            row = connection.execute(
                """
                SELECT COUNT(*) + 1 AS rank
                FROM global_levels
                WHERE xp > COALESCE((SELECT xp FROM global_levels WHERE user_id = ?), 0)
                """,
                (user_id,),
            ).fetchone()
            return int(row["rank"])

        row = connection.execute(
            """
            SELECT COUNT(*) + 1 AS rank
            FROM guild_levels
            WHERE guild_id = ?
              AND xp > COALESCE((SELECT xp FROM guild_levels WHERE guild_id = ? AND user_id = ?), 0)
            """,
            (guild_id, guild_id, user_id),
        ).fetchone()
        return int(row["rank"])

    def _profile_from_row(self, row, user_id: int, user_name: str, rank: int) -> LevelProfile:
        xp = int(row["xp"]) if row else 0
        message_count = int(row["message_count"]) if row and "message_count" in row.keys() else 0
        level = level_from_xp(xp)
        current_level_xp = xp_for_level(level)
        next_level_xp = xp_for_level(level + 1)

        return LevelProfile(
            user_id=user_id,
            user_name=row["user_name"] if row else user_name,
            xp=xp,
            level=level,
            current_level_xp=current_level_xp,
            next_level_xp=next_level_xp,
            rank=rank,
            message_count=message_count,
        )


def xp_for_level(level: int) -> int:
    return 100 * level * level


def level_from_xp(xp: int) -> int:
    level = 0
    while xp >= xp_for_level(level + 1):
        level += 1
    return level
