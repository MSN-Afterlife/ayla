"""Explicit routing for the opt-in, isolated Ayla Discord deployment."""

from bot.config import Settings
from bot.services.economy_service import EconomyService
from bot.services.economy_write_gate import EconomyWriteGate


PILOT_COMMANDS = frozenset({
    "saldo", "daily", "pagar", "addmoney", "coinflip", "dado", "slots",
    "roleta", "highlow", "21", "cartaalta", "apostar",
    "level", "leaderboard", "addxp",
})


def guild_mode(settings: Settings, guild_id: int | None) -> str:
    if settings.isolated_production_guild_id is not None:
        return "pilot" if guild_id == settings.isolated_production_guild_id else "blocked"
    if not settings.isolated_economy_guild_ids:
        return "legacy"
    if guild_id in settings.isolated_economy_guild_ids:
        return "pilot"
    if guild_id is not None and guild_id == settings.primary_guild_id:
        return "legacy"
    return "blocked"


def command_allowed(settings: Settings, guild_id: int | None, command: str) -> bool:
    mode = guild_mode(settings, guild_id)
    return mode == "legacy" or (mode == "pilot" and command in PILOT_COMMANDS)


class GuildEconomyRouter:
    def __init__(self, settings: Settings, write_gate: EconomyWriteGate | None = None) -> None:
        self.settings = settings
        self.write_gate = write_gate
        self._legacy = EconomyService(settings, write_gate=write_gate)
        self._guilds: dict[int, EconomyService] = {}

    def resolve(self, guild_id: int | None) -> EconomyService:
        mode = guild_mode(self.settings, guild_id)
        if mode == "legacy":
            return self._legacy
        if mode == "blocked" or guild_id is None:
            raise ValueError("A economia não está habilitada neste servidor.")
        if guild_id not in self._guilds:
            self._guilds[guild_id] = EconomyService.for_guild(
                self.settings, guild_id, write_gate=self.write_gate,
            )
        return self._guilds[guild_id]
