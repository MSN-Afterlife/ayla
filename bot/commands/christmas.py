import asyncio

import discord
from discord import app_commands

from bot.services.christmas import CHRISTMAS
from bot.services.seasonal import SeasonalError
from bot.services.seasonal_trees import GLOBAL, SeasonalTrees
from bot.services.seasonal_tree_image import render_tree

ERRORS = {
    "event_not_active": "O evento não está aceitando ações agora.",
    "item_not_found": "Não encontrei esse enfeite.",
    "out_of_stock": "Esse enfeite esgotou.",
    "insufficient_flakes": "Faltam Flocos pra comprar esse enfeite.",
}


def setup_christmas_commands(bot, store):
    class ChristmasGroup(app_commands.Group):
        async def interaction_check(self, interaction: discord.Interaction) -> bool:
            guild = bot._seasonal_guild()
            if guild is not None and guild.id == interaction.guild_id:
                return True
            await interaction.response.send_message("O Natal está restrito ao servidor do MSN.", ephemeral=True)
            return False

    natal = ChristmasGroup(name="natal", description="Christmas Live do MSN Afterlife", guild_only=True)

    async def execute(interaction, action, *args):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            return await asyncio.to_thread(action, CHRISTMAS, *args)
        except SeasonalError as exc:
            await interaction.followup.send(ERRORS.get(exc.code, "Não consegui concluir essa ação."), ephemeral=True)
            return None

    @natal.command(name="perfil", description="Veja seus Flocos e seu progresso de hoje")
    async def perfil(interaction: discord.Interaction):
        p = await execute(interaction, store.profile, str(interaction.user.id))
        if p:
            daily = "Já resgatado hoje" if p["claimed_today"] else "Use /natal presente"
            status = {"active": "Aberto", "scheduled": "Em breve", "draft": "Em preparação",
                      "settlement": "Encerrado", "archived": "Arquivado"}.get(p["state"], "Indisponível")
            await interaction.followup.send(f"🎄 {status} · ❄️ {p['balance']} Flocos · {daily}", ephemeral=True)

    @natal.command(name="presente", description="Abra seu presente natalino diário")
    async def presente(interaction: discord.Interaction):
        r = await execute(interaction, store.daily, str(interaction.user.id))
        if r:
            i = r["item"]
            if r["already_claimed"]:
                body = f"Você já abriu o presente de hoje: {i['glyph']} {i['name']}."
            else:
                body = f"🎁 +{r['coins']} Flocos e {i['glyph']} **{i['name']}** ({i['rarity']})!"
            await interaction.followup.send(body, ephemeral=True)

    @natal.command(name="enfeites", description="Veja o seu inventário natalino")
    async def enfeites(interaction: discord.Interaction):
        p = await execute(interaction, store.profile, str(interaction.user.id))
        if p:
            body = "\n".join(f"{i['glyph']} {i['name']} ×{i['quantity']}" for i in p["inventory"])
            await interaction.followup.send(body or "Sem enfeites ainda. Comece em /natal presente!", ephemeral=True)

    @natal.command(name="loja", description="Consulte enfeites e preços em Flocos")
    async def loja(interaction: discord.Interaction):
        r = await execute(interaction, store.shop)
        if r:
            body = "\n".join(f"{i['glyph']} **{i['name']}** · {i['price']} ❄️ · `{i['sku']}`"
                             + (" (esgotado)" if i["stock"] == 0 else "") for i in r["items"])
            await interaction.followup.send(body or "Loja sem itens no momento.", ephemeral=True)

    @natal.command(name="comprar", description="Compre um enfeite com Flocos")
    async def comprar(interaction: discord.Interaction, enfeite: str):
        r = await execute(interaction, store.buy, str(interaction.user.id), enfeite, str(interaction.id))
        if r:
            i = r["item"]
            await interaction.followup.send(f"{i['glyph']} **{i['name']}** · {r['paid']} Flocos.", ephemeral=True)

    @comprar.autocomplete("enfeite")
    async def completar(interaction: discord.Interaction, current: str):
        r = await asyncio.to_thread(store.shop, CHRISTMAS)
        q = current.casefold()
        return [
            app_commands.Choice(name=f"{i['glyph']} {i['name']} · {i['price']} Flocos", value=i["sku"])
            for i in r["items"] if i["stock"] != 0 and q in (i["sku"] + " " + i["name"]).casefold()
        ][:25]

    @natal.command(name="arvore", description="Veja sua árvore ou visite a de outro membro")
    async def arvore(interaction: discord.Interaction, membro: discord.Member | None = None):
        viewer = str(interaction.user.id)
        owner = str(membro.id) if membro else viewer
        tree = await execute(interaction, SeasonalTrees(store).read, viewer, owner)
        if tree:
            png = await asyncio.to_thread(render_tree, tree)
            await interaction.followup.send(
                "🎄 Árvore pessoal. Abra a central do Natal no site para decorar a sua.",
                file=discord.File(png, filename="arvore.png"), ephemeral=True,
            )

    @natal.command(name="arvore-global", description="Veja a árvore montada por todo o MSN")
    async def arvore_global(interaction: discord.Interaction):
        tree = await execute(interaction, SeasonalTrees(store).read, str(interaction.user.id), GLOBAL)
        if tree:
            png = await asyncio.to_thread(render_tree, tree)
            await interaction.followup.send("🎄 Árvore comunitária do MSN.",
                                            file=discord.File(png, filename="arvore-do-msn.png"), ephemeral=True)

    bot.tree.add_command(natal)
