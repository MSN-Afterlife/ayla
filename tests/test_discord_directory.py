import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord import app_commands
from discord.ext import commands
import pytest

from bot.commands.discord_directory import setup_discord_directory_commands


_DATE = datetime(2024, 4, 1, tzinfo=timezone.utc)
_GUILD_ID = 123


@pytest.fixture
def bot():
    instance = commands.Bot(command_prefix="a!", intents=discord.Intents.none())
    setup_discord_directory_commands(instance)
    return instance


def _interaction(guild, *, channel=None):
    return SimpleNamespace(
        guild=guild, channel=channel, user=None,
        response=SimpleNamespace(send_message=AsyncMock()),
    )


def _channel(bot, *, view_channel, guild_id=_GUILD_ID):
    return app_commands.AppCommandChannel(
        state=bot._connection,
        data={
            "id": "456",
            "type": discord.ChannelType.text.value,
            "name": "canal-reservado",
            "topic": "não deve aparecer na resposta",
            "permissions": str(discord.Permissions(view_channel=view_channel).value),
        },
        guild_id=guild_id,
    )


@pytest.mark.parametrize("name", ["serverinfo", "serverbanner", "roleinfo", "channelinfo"])
def test_commands_registered_as_guild_only(bot, name):
    assert bot.tree.get_command(name).guild_only


def test_serverinfo_basic_fields_without_icon_or_member_count(bot):
    interaction = _interaction(SimpleNamespace(
        id=_GUILD_ID, name="MSN", icon=None, member_count=None, created_at=_DATE,
    ))
    asyncio.run(bot.tree.get_command("serverinfo").callback(interaction))
    payload = interaction.response.send_message.await_args.kwargs
    assert [field.name for field in payload["embed"].fields] == ["ID do servidor", "Criado em"]
    assert payload["allowed_mentions"].to_dict() == {"parse": []}


@pytest.mark.parametrize("has_banner", [False, True])
def test_serverbanner_missing_or_native_discord_asset(bot, has_banner):
    url = "https://cdn.discordapp.com/banners/123/xyz.png?size=1024"
    banner = discord.Asset(bot._connection, url=url, key="xyz") if has_banner else None
    interaction = _interaction(SimpleNamespace(name="MSN", banner=banner))
    asyncio.run(bot.tree.get_command("serverbanner").callback(interaction))
    send = interaction.response.send_message
    if not has_banner:
        send.assert_awaited_once_with("Este servidor não tem banner configurado.", ephemeral=True)
    else:
        embed = send.await_args.kwargs["embed"]
        assert embed.image.url == embed.url == url.replace("1024", "4096")


def test_roleinfo_omits_permission_details_and_member_lists(bot):
    guild = SimpleNamespace(id=_GUILD_ID)
    role = SimpleNamespace(
        guild=guild, id=321, name="**Staff**", created_at=_DATE, color=discord.Color.default(),
    )
    interaction = _interaction(guild)
    asyncio.run(bot.tree.get_command("roleinfo").callback(interaction, role))
    embed = interaction.response.send_message.await_args.kwargs["embed"]
    assert embed.title != role.name
    assert [field.name for field in embed.fields] == ["ID do cargo", "Criado em", "Cor"]
    assert embed.fields[-1].value == "Padrão"


@pytest.mark.parametrize("explicit_channel", [False, True])
def test_channelinfo_visible_channel_is_ephemeral_and_omits_topic(bot, explicit_channel):
    channel = _channel(bot, view_channel=True)
    interaction = _interaction(SimpleNamespace(id=_GUILD_ID), channel=channel)
    callback = bot.tree.get_command("channelinfo").callback
    asyncio.run(callback(interaction, channel) if explicit_channel else callback(interaction))
    payload = interaction.response.send_message.await_args.kwargs
    assert payload["ephemeral"]
    assert [field.name for field in payload["embed"].fields] == ["ID do canal", "Tipo", "Criado em"]
    assert payload["embed"].title == "Canal: canal-reservado"


def test_channelinfo_fails_closed_on_hidden_other_guild_and_private_thread(bot):
    hidden = _channel(bot, view_channel=False)
    foreign = _channel(bot, view_channel=True, guild_id=_GUILD_ID + 1)
    private = SimpleNamespace(
        type=discord.ChannelType.private_thread, guild_id=_GUILD_ID, name="secreto",
    )
    callback = bot.tree.get_command("channelinfo").callback
    for channel in [hidden, foreign, private]:
        interaction = _interaction(SimpleNamespace(id=_GUILD_ID))
        asyncio.run(callback(interaction, channel))
        interaction.response.send_message.assert_awaited_once_with(
            "Não consigo mostrar informações desse canal.", ephemeral=True,
        )
