"""Exact Discord guild routing, separate from Ayla's global account data."""

from bot.config import Settings

ONBOARD_COMMANDS = frozenset({
    "saldo", "daily", "pagar", "coinflip", "dado", "slots", "roleta",
    "highlow", "21", "cartaalta", "apostar", "level", "leaderboard",
    "levelglobal", "leaderboardglobal", "rankglobal", "rank",
})
LOCAL_ADMIN_COMMANDS = frozenset({
    "statusgeral", "ban", "bansilence", "unban", "kick", "mute", "unmute",
    "warn", "historico", "removerwarn", "limparwarns", "purge", "slowmode",
    "lock", "unlock", "modconfig",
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
    if command in LOCAL_ADMIN_COMMANDS:
        return guild_id is not None
    mode = guild_mode(settings, guild_id)
    return (
        mode == "legacy"
        or (mode == "onboard" and command in ONBOARD_COMMANDS)
        or (mode == "dm" and command in DM_READ_COMMANDS)
    )
