import asyncio

import discord
from discord import app_commands

from bot.services.christmas import CHRISTMAS
from bot.services.seasonal import SeasonalError
from bot.services.seasonal_trees import GLOBAL, SeasonalTrees
from bot.services.seasonal_social import SeasonalSocial
from bot.services.seasonal_tree_image import render_tree

ERRORS = {
    "event_not_active": "O evento não está aceitando ações agora.",
    "item_not_found": "Não encontrei esse enfeite.",
    "out_of_stock": "Esse enfeite esgotou.",
    "insufficient_flakes": "Faltam Flocos pra comprar esse enfeite.",
    "ornament_unavailable": "Esse enfeite não está livre no seu inventário.",
    "self_vote": "Você não pode votar na sua própria árvore.",
    "self_gift": "Escolha outro membro pra presentear.",
    "participation_required": "Abra um presente do evento antes de votar.",
    "candidate_tree_empty": "Essa árvore ainda está sem enfeites.",
    "gift_daily_limit": "Você já enviou cinco presentes hoje.",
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

    @natal.command(name="votar", description="Vote na árvore de outro membro")
    async def votar(interaction: discord.Interaction, membro: discord.Member):
        if membro.bot:
            await interaction.response.send_message("Escolha um membro do evento.", ephemeral=True)
            return
        result = await execute(interaction, SeasonalSocial(store).vote, str(interaction.user.id), str(membro.id))
        if result:
            text = "⭐ Voto registrado." if result["counted"] else "Você já votou nessa árvore."
            await interaction.followup.send(text, ephemeral=True)

    @natal.command(name="presentear", description="Envie um enfeite livre do seu inventário")
    async def presentear(interaction: discord.Interaction, membro: discord.Member, enfeite: str,
                          anonimo: bool = False):
        if membro.bot:
            await interaction.response.send_message("Escolha um membro do evento.", ephemeral=True)
            return
        result = await execute(interaction, SeasonalSocial(store).gift, str(interaction.user.id),
                               str(membro.id), enfeite, str(interaction.id), anonimo)
        if result:
            await interaction.followup.send("🎁 Presente entregue na caixa do membro.", ephemeral=True)

    @presentear.autocomplete("enfeite")
    async def enfeite_presente(interaction: discord.Interaction, current: str):
        r = await asyncio.to_thread(store.profile, CHRISTMAS, str(interaction.user.id))
        q = current.casefold()
        return [app_commands.Choice(name=f"{i['glyph']} {i['name']}", value=i["sku"])
                for i in r["inventory"] if q in (i["sku"] + " " + i["name"]).casefold()][:25]

    @natal.command(name="caixa", description="Veja os presentes recebidos")
    async def caixa(interaction: discord.Interaction):
        result = await execute(interaction, SeasonalSocial(store).inbox, str(interaction.user.id))
        if result:
            guild = interaction.guild
            def sender_name(identifier):
                if identifier is None:
                    return "Anônimo"
                member = guild.get_member(int(identifier))
                return discord.utils.escape_markdown(member.display_name)[:45] if member else "Membro do MSN"
            body = "\n".join(f"{i['glyph']} {i['name']} · {sender_name(i['sender'])} · {i['day']}" for i in result["gifts"])
            await interaction.followup.send(body[:1950] or "Nenhum presente recebido ainda.",
                                            allowed_mentions=discord.AllowedMentions.none(), ephemeral=True)

    @natal.command(name="ranking", description="Veja os três rankings do Natal")
    async def ranking(interaction: discord.Interaction):
        result = await execute(interaction, SeasonalSocial(store).ranking)
        if result:
            board = discord.Embed(title="🏆 Rankings do Natal", color=0x227c72)
            guild = interaction.guild
            for key,label in (("collector","Colecionador"),("decorator","Decorador"),("spirit","Espírito natalino")):
                rows = []
                for rank, record in enumerate(result[key], start=1):
                    member = guild.get_member(int(record["member"]))
                    if member:
                        name = discord.utils.escape_markdown(member.display_name)[:45]
                        rows.append(f"{rank}. {name} · {record['score']}")
                board.add_field(name=label, value="\n".join(rows) or "Sem pontuação ainda.", inline=False)
            await interaction.followup.send(embed=board, allowed_mentions=discord.AllowedMentions.none(), ephemeral=True)

    bot.tree.add_command(natal)
