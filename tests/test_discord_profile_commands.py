import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

from bot.commands.profile import setup_profile_commands


def _fixtures():
    bot = commands.Bot(command_prefix="a!", intents=discord.Intents.none())
    setup_profile_commands(bot)

    def asset(path, animated=False):
        return discord.Asset(bot._connection, url=f"https://cdn.discordapp.com/{path}", key="hash", animated=animated)

    date = datetime(2026, 1, 25, tzinfo=timezone.utc)
    author = SimpleNamespace(
        id=42, name="mounk", display_name="Mounk no servidor", created_at=date, joined_at=date,
        premium_since=date, display_avatar=asset("guilds/7/users/42/avatars/a_hash.gif", True),
        avatar=asset("avatars/42/hash.png"), default_avatar=asset("embed/avatars/2.png"),
        public_flags=[("hypesquad_brilliance", True), ("active_developer", False), ("unknown", True)],
        top_role=SimpleNamespace(name="Designer", is_default=lambda: False),
    )
    return bot, author


def test_useravatar_defaults_to_current_server_avatar_and_can_return_global():
    bot, author = _fixtures()
    command = bot.get_command("useravatar")
    ctx = SimpleNamespace(guild=SimpleNamespace(name="MSN"), author=author, send=AsyncMock())

    asyncio.run(command.callback(ctx))
    sent = ctx.send.await_args.kwargs
    assert sent["embed"].image.url.endswith("a_hash.gif?size=4096")
    assert sent["view"].children[0].label == "Abrir no navegador"
    assert sent["view"].children[0].url == sent["embed"].image.url
    assert sent["allowed_mentions"].to_dict() == {"parse": []}

    other = SimpleNamespace(**{**vars(author), "display_name": "Outro", "avatar": None})
    asyncio.run(command.callback(ctx, usuario=other, global_=True))
    assert ctx.send.await_args.kwargs["embed"].image.url.endswith("embed/avatars/2.png?size=4096")
    assert ctx.send.await_args.kwargs["embed"].title == "Avatar de Outro"


def test_userinfo_sends_public_account_and_membership_cards():
    bot, author = _fixtures()
    ctx = SimpleNamespace(guild=SimpleNamespace(name="MSN"), author=author, send=AsyncMock())
    asyncio.run(bot.get_command("userinfo").callback(ctx))

    sent = ctx.send.await_args.kwargs
    account, membership = sent["embeds"]
    assert account.thumbnail.url.endswith("a_hash.gif?size=256")
    assert {f.name: f.value for f in account.fields} == {
        "Usuário": "mounk", "ID": "42", "Criada em": discord.utils.format_dt(author.created_at, "F"),
        "Insígnias públicas": "HypeSquad Brilliance",
    }
    assert {f.name: f.value for f in membership.fields} == {
        "Nome no servidor": "Mounk no servidor", "Entrou em": discord.utils.format_dt(author.joined_at, "F"),
        "Cargo mais alto": "Designer", "Impulsionando desde": discord.utils.format_dt(author.premium_since, "F"),
    }
    assert sent["view"].children[0].url.endswith("avatars/42/hash.png?size=4096")


def test_profile_slash_commands_are_guild_only_and_dm_is_rejected():
    bot, author = _fixtures()
    for name in ("useravatar", "userinfo", "userbanner"):
        assert bot.tree.get_command(name).guild_only
        ctx = SimpleNamespace(guild=None, author=author, send=AsyncMock())
        asyncio.run(bot.get_command(name).callback(ctx))
        ctx.send.assert_awaited_once_with("Este comando só funciona dentro de um servidor.", ephemeral=True)


def test_userbanner_handles_no_banner_api_failure_and_success():
    bot, author = _fixtures()
    ctx = SimpleNamespace(guild=SimpleNamespace(name="MSN"), author=author, send=AsyncMock())
    command = bot.get_command("userbanner")
    bot.fetch_user = AsyncMock(return_value=SimpleNamespace(banner=None))
    asyncio.run(command.callback(ctx))
    bot.fetch_user.assert_awaited_once_with(author.id)
    ctx.send.assert_awaited_once_with("Este perfil não tem banner configurado.", ephemeral=True)

    bot.fetch_user.side_effect = discord.HTTPException(SimpleNamespace(status=503, reason="Unavailable"), "erro")
    asyncio.run(command.callback(ctx))
    assert ctx.send.await_args.args == ("Não consegui consultar o banner agora.",)
    assert ctx.send.await_args.kwargs["ephemeral"]

    bot.fetch_user.side_effect = None
    bot.fetch_user.return_value = SimpleNamespace(banner=author.display_avatar)
    asyncio.run(command.callback(ctx))
    sent = ctx.send.await_args.kwargs
    assert sent["embed"].image.url.endswith("a_hash.gif?size=4096")
    assert sent["view"].children[0].url == sent["embed"].image.url
