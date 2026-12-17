import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, time as datetime_time, timedelta
from pathlib import Path

from bot.config import Settings
from bot.services.economy_write_gate import EconomyWriteGate


DAILY_AMOUNT = 1500


@dataclass(frozen=True)
class EconomyProfile:
    user_id: int
    balance: int
    daily_streak: int
    last_daily_at: int | None


@dataclass(frozen=True)
class DailyClaim:
    profile: EconomyProfile
    remaining_seconds: int | None
    amount: int = 0
    bonus: int = 0


class EconomyService:
    def __init__(
        self, settings: Settings, write_gate: EconomyWriteGate | None = None,
        *, guild_id: int | None = None,
    ) -> None:
        if guild_id is not None and (type(guild_id) is not int or not 0 < guild_id < 2**64):
            raise ValueError("guild_id must be a positive Discord snowflake")
        # Use text for unsigned Discord snowflakes (SQLite INTEGER is signed).
        self._scope = (str(guild_id),) if guild_id is not None else ()
        self._profiles = "guild_economy_profiles" if self._scope else "economy_profiles"
        self._settings_table = "guild_economy_settings" if self._scope else "economy_settings"
        self._scope_where = "guild_id = ? AND " if self._scope else ""
        self._scope_column = "guild_id, " if self._scope else ""
        self._scope_value = "?, " if self._scope else ""
        self._database_path = Path(settings.levels_database_path)
        self._database_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_gate = write_gate or EconomyWriteGate.bootstrap_open(settings.economy_write_gate_state_path)
        self._initialize()

    @classmethod
    def for_guild(
        cls, settings: Settings, guild_id: int, *, write_gate: EconomyWriteGate | None = None,
    ) -> "EconomyService":
        """Open an explicitly selected guild's economy without falling back to legacy."""
        if type(guild_id) is not int or not 0 < guild_id < 2**64:
            raise ValueError("guild_id must be a positive Discord snowflake")
        return cls(settings, write_gate=write_gate, guild_id=guild_id)

    def get_profile(self, user_id: int) -> EconomyProfile:
        with closing(self._connect()) as connection:
            row = connection.execute(
                f"SELECT user_id, balance, daily_streak, last_daily_at FROM {self._profiles} "
                f"WHERE {self._scope_where}user_id = ?", (*self._scope, user_id),
            ).fetchone()
            if not row:
                with self._write_gate.write():
                    self._ensure_profile(connection, user_id)
                connection.commit()
                row = connection.execute(
                    f"SELECT user_id, balance, daily_streak, last_daily_at FROM {self._profiles} "
                    f"WHERE {self._scope_where}user_id = ?", (*self._scope, user_id),
                ).fetchone()

        return EconomyProfile(
            user_id=user_id,
            balance=int(row["balance"]),
            daily_streak=int(row["daily_streak"]),
            last_daily_at=int(row["last_daily_at"]) if row["last_daily_at"] is not None else None,
        )

    def claim_daily(self, user_id: int, *, bypass_cooldown: bool = False) -> DailyClaim:
        now = int(time.time())
        today = _local_date(now)
        with self._write_gate.write():
            with closing(self._connect()) as connection:
                if self._scope:
                    # Read the cooldown under the same transaction as the credit.
                    connection.execute("BEGIN IMMEDIATE")
                    self._ensure_profile(connection, user_id)
                    row = connection.execute(
                        f"SELECT balance, daily_streak, last_daily_at FROM {self._profiles} "
                        f"WHERE {self._scope_where}user_id = ?", (*self._scope, user_id),
                    ).fetchone()
                    profile = EconomyProfile(user_id, row["balance"], row["daily_streak"], row["last_daily_at"])
                else:
                    profile = self.get_profile(user_id)
                same_day = profile.last_daily_at is not None and _local_date(profile.last_daily_at) == today
                if same_day and not bypass_cooldown:
                    # O daily continua bloqueado, mas o site precisa conseguir exibir
                    # quanto o usuario receberia. Este e apenas um preview: nenhum
                    # dado da economia e alterado neste caminho.
                    streak = max(profile.daily_streak, 1)
                    bonus = min(streak * 100, 1000)
                    amount = DAILY_AMOUNT + bonus
                    return DailyClaim(profile, _seconds_until_next_local_midnight(now), amount, bonus)

                yesterday = today - timedelta(days=1)
                if same_day:
                    # Repeated admin tests do not inflate the streak; they only bypass the lockout.
                    streak = max(profile.daily_streak, 1)
                else:
                    streak = profile.daily_streak + 1 if profile.last_daily_at is not None and _local_date(profile.last_daily_at) == yesterday else 1
                bonus = min(streak * 100, 1000)
                amount = DAILY_AMOUNT + bonus
                connection.execute(
                    f"""
                    UPDATE {self._profiles}
                    SET balance = balance + ?, daily_streak = ?, last_daily_at = ?, updated_at = ?
                    WHERE {self._scope_where}user_id = ?
                    """,
                    (amount, streak, now, now, *self._scope, user_id),
                )
                connection.commit()

        return DailyClaim(self.get_profile(user_id), None, amount, bonus)

    def transfer(self, sender_id: int, receiver_id: int, amount: int) -> tuple[EconomyProfile, EconomyProfile]:
        if amount <= 0:
            raise ValueError("O valor precisa ser maior que zero.")
        if sender_id == receiver_id:
            raise ValueError("Voce nao pode pagar a si mesmo.")

        now = int(time.time())
        with self._write_gate.write():
            with closing(self._connect()) as connection:
                self._ensure_profile(connection, sender_id)
                self._ensure_profile(connection, receiver_id)
                sender = connection.execute(f"SELECT balance FROM {self._profiles} WHERE {self._scope_where}user_id = ?", (*self._scope, sender_id)).fetchone()
                if int(sender["balance"]) < amount:
                    raise ValueError("Saldo insuficiente.")

                connection.execute(f"UPDATE {self._profiles} SET balance = balance - ?, updated_at = ? WHERE {self._scope_where}user_id = ?", (amount, now, *self._scope, sender_id))
                connection.execute(f"UPDATE {self._profiles} SET balance = balance + ?, updated_at = ? WHERE {self._scope_where}user_id = ?", (amount, now, *self._scope, receiver_id))
                connection.commit()

        return self.get_profile(sender_id), self.get_profile(receiver_id)

    def add_balance(self, user_id: int, amount: int) -> EconomyProfile:
        now = int(time.time())
        with self._write_gate.write():
            with closing(self._connect()) as connection:
                self._ensure_profile(connection, user_id)
                row = connection.execute(f"SELECT balance FROM {self._profiles} WHERE {self._scope_where}user_id = ?", (*self._scope, user_id)).fetchone()
                new_balance = int(row["balance"]) + amount
                if new_balance < 0:
                    raise ValueError("Saldo insuficiente.")
                connection.execute(
                f"UPDATE {self._profiles} SET balance = ?, updated_at = ? WHERE {self._scope_where}user_id = ?",
                    (new_balance, now, *self._scope, user_id),
                )
                connection.commit()
        return self.get_profile(user_id)

    def can_afford(self, user_id: int, amount: int) -> bool:
        return self.get_profile(user_id).balance >= amount

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with closing(self._connect()) as connection:
            row = connection.execute(f"SELECT value FROM {self._settings_table} WHERE {self._scope_where}key = ?", (*self._scope, key)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        now = int(time.time())
        with closing(self._connect()) as connection:
            connection.execute(
                f"""
                INSERT INTO {self._settings_table} ({self._scope_column}key, value, updated_at)
                VALUES ({self._scope_value}?, ?, ?)
                ON CONFLICT({self._scope_column}key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (*self._scope, key, value, now),
            )
            connection.commit()

    def _initialize(self) -> None:
        if self._scope:
            with closing(self._connect()) as connection:
                connection.executescript("""
                    CREATE TABLE IF NOT EXISTS guild_economy_profiles (
                        guild_id TEXT NOT NULL,
                        user_id INTEGER NOT NULL,
                        balance INTEGER NOT NULL DEFAULT 0,
                        daily_streak INTEGER NOT NULL DEFAULT 0,
                        last_daily_at INTEGER,
                        updated_at INTEGER NOT NULL,
                        PRIMARY KEY (guild_id, user_id)
                    );
                    CREATE TABLE IF NOT EXISTS guild_economy_settings (
                        guild_id TEXT NOT NULL,
                        key TEXT NOT NULL,
                        value TEXT NOT NULL,
                        updated_at INTEGER NOT NULL,
                        PRIMARY KEY (guild_id, key)
                    );
                """)
            return
        with closing(self._connect()) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS economy_profiles (
                    user_id INTEGER PRIMARY KEY,
                    balance INTEGER NOT NULL DEFAULT 0,
                    daily_streak INTEGER NOT NULL DEFAULT 0,
                    last_daily_at INTEGER,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS economy_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            connection.commit()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._database_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _ensure_profile(self, connection: sqlite3.Connection, user_id: int) -> None:
        now = int(time.time())
        connection.execute(
            f"""
            INSERT OR IGNORE INTO {self._profiles} ({self._scope_column}user_id, balance, daily_streak, updated_at)
            VALUES ({self._scope_value}?, 0, 0, ?)
            """,
            (*self._scope, user_id, now),
        )


def _local_date(timestamp: int):
    return datetime.fromtimestamp(timestamp).date()


def _seconds_until_next_local_midnight(timestamp: int) -> int:
    now = datetime.fromtimestamp(timestamp)
    tomorrow = now.date() + timedelta(days=1)
    next_midnight = datetime.combine(tomorrow, datetime_time.min)
    return max(1, int((next_midnight - now).total_seconds()))
