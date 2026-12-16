"""Read-only Discord directory utilities."""

import discord
from discord import app_commands
from discord.ext import commands
from discord.utils import escape_markdown, format_dt


_COLOR = 0x3498DB
_CHANNEL_TYPES = {
    discord.ChannelType.text: "Texto",
    discord.ChannelType.voice: "Voz",
    discord.ChannelType.category: "Categoria",
    discord.ChannelType.news: "Anúncios",
    discord.ChannelType.stage_voice: "Palco",
    discord.ChannelType.forum: "Fórum",
    discord.ChannelType.media: "Mídia",
    discord.ChannelType.public_thread: "Tópico público",
    discord.ChannelType.news_thread: "Tópico de anúncios",
}


def _channel_visible(channel, viewer, guild_id: int) -> bool:
    # Private thread membership is not always available in the bot's cache.
    if channel.type == discord.ChannelType.private_thread:
        return False
    channel_guild_id = getattr(channel, "guild_id", None)
    if channel_guild_id is None:
        channel_guild_id = getattr(getattr(channel, "guild", None), "id", None)
    if channel_guild_id != guild_id:
        return False
    if isinstance(channel, (app_commands.AppCommandChannel, app_commands.AppCommandThread)):
        # These are the invoker's permissions from Discord's interaction payload.
        return channel.permissions.view_channel
    return isinstance(viewer, discord.Member) and channel.permissions_for(viewer).view_channel


async def _guild(interaction: discord.Interaction) -> discord.Guild | None:
    if interaction.guild is None:
        await interaction.response.send_message(
            "Este comando só funciona dentro de um servidor.", ephemeral=True,
        )
    return interaction.guild


async def _send_embed(
    interaction: discord.Interaction, embed: discord.Embed, *, ephemeral: bool = False,
) -> None:
    await interaction.response.send_message(
        embed=embed, ephemeral=ephemeral, allowed_mentions=discord.AllowedMentions.none(),
    )


def setup_discord_directory_commands(bot: commands.Bot) -> None:
    @bot.tree.command(name="serverinfo", description="Mostra informações deste servidor.")
    @app_commands.guild_only()
    async def serverinfo(interaction: discord.Interaction) -> None:
        guild = await _guild(interaction)
        if guild is None:
            return

        embed = discord.Embed(title=escape_markdown(guild.name), color=_COLOR)
        if guild.icon is not None:
            embed.set_thumbnail(url=guild.icon.with_size(256).url)
        embed.add_field(name="ID do servidor", value=f"`{guild.id}`")
        embed.add_field(name="Criado em", value=format_dt(guild.created_at, "D"))
        if guild.member_count is not None:
            embed.add_field(name="Membros", value=str(guild.member_count))
        await _send_embed(interaction, embed)

    @bot.tree.command(name="serverbanner", description="Mostra o banner deste servidor.")
    @app_commands.guild_only()
    async def serverbanner(interaction: discord.Interaction) -> None:
        guild = await _guild(interaction)
        if guild is None:
            return
        if guild.banner is None:
            await interaction.response.send_message(
                "Este servidor não tem banner configurado.", ephemeral=True,
            )
            return

        url = guild.banner.with_size(4096).url
        embed = discord.Embed(title=f"Banner de {escape_markdown(guild.name)}", url=url, color=_COLOR)
        embed.set_image(url=url)
        await _send_embed(interaction, embed)

    @bot.tree.command(name="roleinfo", description="Mostra informações básicas de um cargo.")
    @app_commands.guild_only()
    @app_commands.describe(cargo="Cargo que você quer consultar.")
    async def roleinfo(interaction: discord.Interaction, cargo: discord.Role) -> None:
        guild = await _guild(interaction)
        if guild is None:
            return
        if cargo.guild.id != guild.id:
            await interaction.response.send_message("Esse cargo não pertence a este servidor.", ephemeral=True)
            return

        embed = discord.Embed(title=escape_markdown(cargo.name), color=cargo.color)
        embed.add_field(name="ID do cargo", value=f"`{cargo.id}`")
        embed.add_field(name="Criado em", value=format_dt(cargo.created_at, "D"))
        embed.add_field(
            name="Cor", value=str(cargo.color).upper() if cargo.color.value else "Padrão",
        )
        await _send_embed(interaction, embed)

    @bot.tree.command(name="channelinfo", description="Mostra informações básicas de um canal visível.")
    @app_commands.guild_only()
    @app_commands.describe(canal="Canal que você quer consultar. Se omitido, usa o canal atual.")
    async def channelinfo(
        interaction: discord.Interaction,
        canal: app_commands.AppCommandChannel | app_commands.AppCommandThread | None = None,
    ) -> None:
        guild = await _guild(interaction)
        if guild is None:
            return
        channel = canal or interaction.channel
        if channel is None or not _channel_visible(channel, interaction.user, guild.id):
            await interaction.response.send_message(
                "Não consigo mostrar informações desse canal.", ephemeral=True,
            )
            return

        embed = discord.Embed(title=f"Canal: {escape_markdown(channel.name)}", color=_COLOR)
        embed.add_field(name="ID do canal", value=f"`{channel.id}`")
        embed.add_field(name="Tipo", value=_CHANNEL_TYPES.get(channel.type, "Outro"))
        embed.add_field(name="Criado em", value=format_dt(channel.created_at, "D"))
        # Visible channels can still be more restricted than where this was invoked.
        await _send_embed(interaction, embed, ephemeral=True)
