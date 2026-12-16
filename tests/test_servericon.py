import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands
import pytest

from bot.commands.basic import setup_basic_commands


@pytest.mark.parametrize("suffix", [".png", ".gif"])
def test_servericon_sends_the_current_guild_icon_at_full_size(suffix):
    bot = commands.Bot(command_prefix="a!", intents=discord.Intents.none())
    setup_basic_commands(bot)
    command = bot.tree.get_command("servericon")
    assert command is not None
    assert command.guild_only
    original_url = f"https://cdn.discordapp.com/icons/42/hash{suffix}?size=1024"
    icon = discord.Asset(bot._connection, url=original_url, key="hash", animated=suffix == ".gif")
    send = AsyncMock()
    interaction = SimpleNamespace(
        guild=SimpleNamespace(name="MSN Depois da Vida", icon=icon),
        response=SimpleNamespace(send_message=send),
    )

    asyncio.run(command.callback(interaction))

    send.assert_awaited_once()
    sent = send.await_args.kwargs
    expected_url = original_url.replace("size=1024", "size=4096")
    assert sent["embed"].title == "Ícone de MSN Depois da Vida"
    assert sent["embed"].image.url == expected_url
    assert sent["embed"].url == expected_url
    assert sent["view"].children[0].url == expected_url
    assert sent["allowed_mentions"].to_dict() == {"parse": []}
    assert not sent.get("ephemeral", False)


@pytest.mark.parametrize(
    ("guild", "message"),
    [
        (None, "Este comando só funciona dentro de um servidor."),
        (SimpleNamespace(icon=None), "Este servidor não tem ícone configurado."),
    ],
)
def test_servericon_handles_missing_guild_or_icon_privately(guild, message):
    bot = commands.Bot(command_prefix="a!", intents=discord.Intents.none())
    setup_basic_commands(bot)
    send = AsyncMock()
    interaction = SimpleNamespace(guild=guild, response=SimpleNamespace(send_message=send))

    asyncio.run(bot.tree.get_command("servericon").callback(interaction))

    send.assert_awaited_once_with(message, ephemeral=True)
