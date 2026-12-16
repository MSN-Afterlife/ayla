"""Discord profile utilities backed only by public account and member metadata."""

import discord
from discord import app_commands
from discord.ext import commands
from discord.utils import escape_markdown, format_dt


_COLOR = 0x3498DB
_PUBLIC_BADGES = {
    "staff": "Equipe do Discord",
    "partner": "Parceiro do Discord",
    "hypesquad": "HypeSquad Events",
    "bug_hunter": "Caçador de bugs",
    "bug_hunter_level_2": "Caçador de bugs (nível 2)",
    "hypesquad_bravery": "HypeSquad Bravery",
    "hypesquad_brilliance": "HypeSquad Brilliance",
    "hypesquad_balance": "HypeSquad Balance",
    "early_supporter": "Apoiador inicial",
    "verified_bot": "Bot verificado",
    "verified_bot_developer": "Desenvolvedor de bot pioneiro",
    "discord_certified_moderator": "Moderador certificado",
    "active_developer": "Desenvolvedor ativo",
}


def _date(value) -> str:
    return format_dt(value, style="F") if value is not None else "Não informado"


def _link(label: str, url: str) -> discord.ui.View:
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label=label, url=url))
    return view


def setup_profile_commands(bot: commands.Bot) -> None:
    @bot.hybrid_command(name="useravatar", description="Mostra o avatar de um membro do servidor.")
    @app_commands.guild_only()
    @app_commands.describe(usuario="Membro a consultar; se omitido, mostra seu avatar.",
                           global_="Mostra o avatar global, mesmo se houver um avatar do servidor.")
    @app_commands.rename(global_="global")
    async def useravatar(ctx: commands.Context, usuario: discord.Member | None = None, global_: bool = False) -> None:
        if ctx.guild is None:
            await ctx.send("Este comando só funciona dentro de um servidor.", ephemeral=True)
            return

        target = usuario or ctx.author
        if global_:
            asset = target.avatar or target.default_avatar
        else:
            asset = target.display_avatar
        url = asset.with_size(4096).url
        embed = discord.Embed(title=f"Avatar de {target.display_name}", color=_COLOR)
        embed.set_image(url=url)
        await ctx.send(embed=embed, view=_link("Abrir no navegador", url),
                       allowed_mentions=discord.AllowedMentions.none())

    @bot.hybrid_command(name="userinfo", description="Mostra dados públicos da conta e do membro no servidor.")
    @app_commands.guild_only()
    @app_commands.describe(usuario="Membro a consultar; se omitido, mostra seus dados.")
    async def userinfo(ctx: commands.Context, usuario: discord.Member | None = None) -> None:
        if ctx.guild is None:
            await ctx.send("Este comando só funciona dentro de um servidor.", ephemeral=True)
            return

        target = usuario or ctx.author
        account = discord.Embed(title=f"Conta de {target.display_name}", color=_COLOR)
        account.set_thumbnail(url=target.display_avatar.with_size(256).url)
        account.add_field(name="Usuário", value=escape_markdown(target.name))
        account.add_field(name="ID", value=str(target.id))
        account.add_field(name="Criada em", value=_date(target.created_at), inline=False)
        badges = [_PUBLIC_BADGES[name] for name, active in target.public_flags if active and name in _PUBLIC_BADGES]
        if badges:
            account.add_field(name="Insígnias públicas", value=", ".join(badges), inline=False)

        membership = discord.Embed(title=f"Membro de {ctx.guild.name}", color=_COLOR)
        membership.add_field(name="Nome no servidor", value=escape_markdown(target.display_name))
        membership.add_field(name="Entrou em", value=_date(target.joined_at))
        if not target.top_role.is_default():
            membership.add_field(name="Cargo mais alto", value=escape_markdown(target.top_role.name))
        if target.premium_since is not None:
            membership.add_field(name="Impulsionando desde", value=_date(target.premium_since), inline=False)

        url = (target.avatar or target.default_avatar).with_size(4096).url
        await ctx.send(embeds=[account, membership], view=_link("Abrir avatar global", url),
                       allowed_mentions=discord.AllowedMentions.none())

    @bot.hybrid_command(name="userbanner", description="Mostra o banner público do perfil de um membro.")
    @app_commands.guild_only()
    @app_commands.describe(usuario="Membro a consultar; se omitido, mostra seu banner.")
    async def userbanner(ctx: commands.Context, usuario: discord.Member | None = None) -> None:
        if ctx.guild is None:
            await ctx.send("Este comando só funciona dentro de um servidor.", ephemeral=True)
            return

        target = usuario or ctx.author
        try:
            profile = await bot.fetch_user(target.id)
        except discord.HTTPException:
            await ctx.send("Não consegui consultar o banner agora.", ephemeral=True)
            return
        if profile.banner is None:
            await ctx.send("Este perfil não tem banner configurado.", ephemeral=True)
            return

        url = profile.banner.with_size(4096).url
        embed = discord.Embed(title=f"Banner de {target.display_name}", color=_COLOR)
        embed.set_image(url=url)
        await ctx.send(embed=embed, view=_link("Abrir no navegador", url),
                       allowed_mentions=discord.AllowedMentions.none())
