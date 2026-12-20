"""Exact Discord guild routing, separate from Ayla's global account data."""

from bot.config import Settings

RETIRED_DISCORD_COMMANDS = frozenset({
    "dailyconfig", "dailybot", "addxp", "migration", "authdev", "musiccheck", "aviso",
    "avisoayla", "avisojson", "avisoimportar", "avisomodelo", "chatconfig", "statusgeral", "addmoney",
})


ONBOARD_COMMANDS = frozenset({
    "saldo", "daily", "pagar", "coinflip", "dado", "slots", "roleta",
    "highlow", "21", "cartaalta", "apostar", "level", "leaderboard",
    "levelglobal", "leaderboardglobal", "rankglobal", "rank",
})
DM_READ_COMMANDS = frozenset({"saldo", "levelglobal", "leaderboardglobal"})


def guild_mode(settings: Settings, guild_id: int | None) -> str:
    if not settings.guild_onboard_ids:
        return "legacy"
    if guild_id in settings.guild_onboard_ids:
        return "onboard"
    if guild_id is None:
        return "dm"
    if guild_id == settings.primary_guild_id or guild_id in settings.guild_legacy_ids:
        return "legacy"
    return "blocked"


def command_allowed(settings: Settings, guild_id: int | None, command: str) -> bool:
    if command.split(" ", 1)[0] in RETIRED_DISCORD_COMMANDS:
        return False
    mode = guild_mode(settings, guild_id)
    return (
        mode == "legacy"
        or (mode == "onboard" and command in ONBOARD_COMMANDS)
        or (mode == "dm" and command in DM_READ_COMMANDS)
    )
