from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from bot.config import Settings
from bot.services.site_api import SiteApiServer
from bot.services.site_directory import SiteDirectory

GUILD = 1479617833083342920
CHAT = 1480001000000000001
RULES = 1480001000000000002
HIDDEN = 1480001000000000003


def make_channel(guild, identifier, name, *, public=True, nsfw=False, mint=True):
    channel = Mock(spec=discord.TextChannel)
    channel.id, channel.name, channel.guild = identifier, name, guild
    channel.topic = None
    channel.is_nsfw.return_value = nsfw
    channel.permissions_for.side_effect = lambda role: SimpleNamespace(
        view_channel=public, create_instant_invite=role == guild.me and mint,
    )
    channel.create_invite = AsyncMock()
    return channel


def invite(channel, now, code="validInvite"):
    return SimpleNamespace(
        code=code, guild=channel.guild, channel=channel,
        expires_at=datetime.fromtimestamp(now + 86000, timezone.utc), created_at=None, max_age=0,
    )


def fixture(tmp_path, *, guild_id=GUILD, channel_ids=f"{CHAT},{RULES},{HIDDEN}"):
    guild = SimpleNamespace(id=GUILD, unavailable=False, default_role=object(), me=object(), features=[])
    chat = make_channel(guild, CHAT, "🎄・bate-papo")
    rules = make_channel(guild, RULES, "regras")
    hidden = make_channel(guild, HIDDEN, "interno", public=False)
    guild.by_category = lambda: [(None, [rules, hidden, chat])]
    now = [1_800_000_000.0]
    chat.create_invite.return_value = invite(chat, now[0], "validChat")
    rules.create_invite.return_value = invite(rules, now[0], "validRules")
    lookup = AsyncMock(side_effect=lambda code: {"validChat": chat.create_invite.return_value,
                                                 "validRules": rules.create_invite.return_value}[code])
    directory = SiteDirectory(
        guild_id=str(guild_id), channels=channel_ids, entry=str(CHAT),
        path=tmp_path / "invites.json", guild_provider=lambda: guild, fetch_invite=lookup, clock=lambda: now[0],
    )
    return directory, now, guild, chat, rules, hidden, lookup


@pytest.mark.asyncio
async def test_directory_uses_live_order_and_approved_public_channels(tmp_path):
    directory, now, guild, chat, rules, hidden, lookup = fixture(tmp_path)
    rules.topic = "   Confira\n os avisos <#1480001000000000003> https://example.invalid/private   "
    hidden.topic = "Não publicar"
    initial = directory.payload()
    assert [row["name"] for row in initial["channels"]] == ["regras", "🎄・bate-papo"]
    assert initial["entry"] == {"id": str(CHAT), "name": chat.name, "url": None}
    assert [row["description"] for row in initial["channels"]] == [
        "Confira os avisos", "O chat geral da comunidade.",
    ]
    chat.topic = "Agora com tópico novo"
    chat.name = "🎄・bate-papo-renomeado"
    assert directory.payload()["channels"][-1] == {
        "id": str(CHAT), "name": chat.name, "description": chat.topic, "url": None,
    }
    chat.topic = "a" * 221
    assert directory.payload()["channels"][-1]["description"] == "a" * 220
    for _ in range(10):
        directory.payload()
    chat.create_invite.assert_not_awaited()
    lookup.assert_not_awaited()
    await directory.refresh()
    assert directory.payload()["entry"]["url"] == "https://discord.gg/validChat"
    chat.create_invite.assert_awaited_once()
    assert chat.create_invite.await_args.kwargs["max_age"] == 86400
    assert chat.create_invite.await_args.kwargs["temporary"] is False
    hidden.create_invite.assert_not_awaited()
    await directory.refresh()
    chat.create_invite.assert_awaited_once()
    assert lookup.await_count == 2
    now[0] += 86401
    assert directory.payload()["entry"]["url"] is None


@pytest.mark.asyncio
async def test_restart_revalidates_saved_invite_without_reminting(tmp_path):
    directory, _, _, _, _, _, _ = fixture(tmp_path)
    await directory.refresh()
    reloaded, _, _, chat, rules, _, lookup = fixture(tmp_path)
    assert reloaded.payload()["entry"]["url"] is None
    await reloaded.refresh()
    assert reloaded.payload()["entry"]["url"] == "https://discord.gg/validChat"
    chat.create_invite.assert_not_awaited()
    rules.create_invite.assert_not_awaited()
    assert lookup.await_count == 2
    assert (tmp_path / "invites.json").stat().st_mode & 0o077 == 0


@pytest.mark.asyncio
async def test_invalid_permissions_or_guild_do_not_publish_or_mint(tmp_path):
    directory, _, guild, chat, rules, hidden, lookup = fixture(tmp_path)
    chat.is_nsfw.return_value = True
    rules.permissions_for.side_effect = lambda role: SimpleNamespace(view_channel=True, create_instant_invite=False)
    await directory.refresh()
    assert directory.payload()["entry"] is None
    assert directory.payload()["channels"] == [
        {"id": str(RULES), "name": "regras", "description": None, "url": None}
    ]
    for channel in chat, rules, hidden:
        channel.create_invite.assert_not_awaited()
    guild.features.append("INVITES_DISABLED")
    assert directory.payload() is None
    wrong, _, _, _, _, _, _ = fixture(tmp_path, guild_id=1480001100000000001)
    assert wrong.payload() is None
    invalid, _, _, _, _, _, _ = fixture(tmp_path, channel_ids=f"{RULES},{HIDDEN}")
    assert not invalid.enabled


@pytest.mark.asyncio
async def test_cross_guild_and_transient_failures_never_leak_or_create_again(tmp_path):
    directory, now, guild, chat, rules, hidden, lookup = fixture(tmp_path)
    raw = invite(chat, now[0])
    raw.guild = SimpleNamespace(id=GUILD + 1)
    chat.create_invite.return_value = raw
    await directory.refresh()
    assert directory.payload()["entry"]["url"] is None
    chat.create_invite.return_value = invite(chat, now[0], "validChat")
    await directory.refresh()
    assert directory.payload()["entry"]["url"] == "https://discord.gg/validChat"
    made = chat.create_invite.await_count
    lookup.side_effect = TimeoutError()
    await directory.refresh()
    assert directory.payload()["entry"]["url"] is None
    assert chat.create_invite.await_count == made


@pytest.mark.asyncio
async def test_http_handler_authenticates_and_reads_no_discord(tmp_path):
    directory, _, _, chat, _, _, lookup = fixture(tmp_path)
    api = SiteApiServer(
        Settings(discord_token="test", site_api_key="api-secret", levels_database_path=str(tmp_path / "levels.sqlite3"),
                 moderation_database_path=str(tmp_path / "mod.sqlite3")),
        lambda: True,
    )
    api._directory = directory
    refusal = await api._site_directory(SimpleNamespace(headers={"Authorization": "Bearer bad"}))
    assert refusal.status == 401
    request = SimpleNamespace(headers={"Authorization": "Bearer api-secret"}, query={"channelId": "anything"})
    response = await api._site_directory(request)
    assert response.status == 200
    assert response.headers["Cache-Control"] == "no-store"
    chat.create_invite.assert_not_awaited()
    lookup.assert_not_awaited()

