import logging
from contextlib import closing

import discord
from discord import app_commands
from discord.ext import commands

from bot.services.minecraft_identity import (
    MinecraftConflict,
    MinecraftIdentityStore,
    MinecraftLinkError,
    MinecraftOfflineSessionRequiresLogin,
)

logger = logging.getLogger(__name__)


def setup_minecraft_commands(bot: commands.Bot, store: MinecraftIdentityStore) -> None:
    @bot.group(name="minecraft", invoke_without_command=True)
    async def minecraft_prefix(ctx: commands.Context) -> None:
        await ctx.send("Use `a!minecraft link CODIGO` ou `a!minecraft status`.")

    @minecraft_prefix.command(name="link")
    async def minecraft_link_prefix(ctx: commands.Context, code: str) -> None:
        await _link(ctx, store, code)

    @minecraft_prefix.command(name="status")
    async def minecraft_status_prefix(ctx: commands.Context) -> None:
        await _status(ctx, store)

    bot.tree.add_command(build_minecraft_slash_group(store))


def build_minecraft_slash_group(store: MinecraftIdentityStore) -> app_commands.Group:
    group = app_commands.Group(name="minecraft", description="Vinculacao da conta Minecraft")

    @group.command(name="link", description="Vincula um codigo Minecraft a sua conta Discord")
    @app_commands.describe(code="Codigo de 6 caracteres recebido ao entrar no Minecraft")
    async def minecraft_link_slash(interaction: discord.Interaction, code: str) -> None:
        await _link(interaction, store, code)

    @group.command(name="status", description="Mostra o status da sua conta Minecraft")
    async def minecraft_status_slash(interaction: discord.Interaction) -> None:
        await _status(interaction, store)

    return group


async def _link(target, store: MinecraftIdentityStore, code: str) -> None:
    user = target.user if isinstance(target, discord.Interaction) else target.author
    try:
        result = store.link_code(str(user.id), user.display_name, code)
    except MinecraftOfflineSessionRequiresLogin:
        logger.info("Minecraft offline session requires server authentication discord_user_id=%s", user.id)
        await _reply(target, "Sua identidade Minecraft ja esta vinculada. Este cliente nao precisa de um novo vinculo; entre com sua identidade existente e autentique-se no servidor.")
        return
    except MinecraftConflict as error:
        logger.warning("Minecraft link conflict discord_user_id=%s reason=%s", user.id, error)
        await _reply(target, f"Nao foi possivel vincular: {error}")
        return
    except MinecraftLinkError as error:
        await _reply(target, str(error))
        return
    if result.get("identity_state") == "CANONICAL_FOUND" and result.get("message"):
        await _reply(target, result["message"])
        return
    account = result["minecraft_account"]
    identity = result["identity"]
    await _reply(target, f"✅ Conta Minecraft vinculada com sucesso.\n\nPlataforma: {account['platform'].title()}\nMinecraft: {account['current_username']}\nIdentidade: {identity['canonical_name']}")


async def _status(target, store: MinecraftIdentityStore) -> None:
    user = target.user if isinstance(target, discord.Interaction) else target.author
    # This query intentionally exposes only Discord-owned status, never internal UUIDs.
    with closing(store._connect()) as connection:
        identity = connection.execute("SELECT * FROM minecraft_identities WHERE discord_user_id=?", (str(user.id),)).fetchone()
        accounts = connection.execute("SELECT * FROM minecraft_accounts WHERE identity_id=? ORDER BY CASE platform WHEN 'java' THEN 0 ELSE 1 END", (identity["id"],)).fetchall() if identity else []
    if not accounts:
        await _reply(target, "Nenhuma conta Minecraft esta vinculada.")
        return
    lines = [f"Identidade: {identity['canonical_name']}", f"Status: {'enabled' if identity['enabled'] else 'disabled'}"]
    for account in accounts:
        lines.extend(["", f"{account['platform'].title()}:", account["current_username"]])
    await _reply(target, "\n".join(lines))


async def _reply(target, message: str) -> None:
    if isinstance(target, discord.Interaction):
        if target.response.is_done():
            await target.followup.send(message, ephemeral=True)
        else:
            await target.response.send_message(message, ephemeral=True)
    else:
        await target.send(message)
