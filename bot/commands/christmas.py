import asyncio

import discord
from discord import app_commands

from bot.services.christmas import CHRISTMAS
from bot.services.seasonal import SeasonalError
from bot.services.seasonal_missions import MISSIONS, SeasonalMissions
from bot.services.seasonal_trades import SeasonalTrades
from bot.services.seasonal_trees import GLOBAL, SeasonalTrees
from bot.services.seasonal_social import SeasonalSocial
from bot.services.seasonal_gift_schedule import SeasonalGiftSchedule
from bot.services.seasonal_history import SeasonalHistory
from bot.services.seasonal_mail import SeasonalMail
from bot.services.seasonal_secret_santa import SeasonalSecretSanta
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
    "invalid_card_message": "Use até 280 caracteres, sem menções, links ou números de contato.",
    "invalid_card_date": "A data precisa estar dentro do evento e não estar no passado.",
    "mail_unavailable": "O correio desse destinatário não está disponível.",
    "card_daily_limit": "Você já enviou três cartões hoje.",
    "self_card": "Escolha outro membro pra mandar o cartão.",
    "card_not_found": "Não encontrei esse cartão entre os que você recebeu.",
    "invalid_mission": "Não encontrei essa missão.",
    "mission_incomplete": "Termine a missão antes de resgatar.",
    "trade_item_unavailable": "Um dos enfeites não está mais livre. Nenhum item foi trocado.",
    "trade_closed": "Essa proposta já foi encerrada ou passou do prazo.",
    "trade_not_found": "Não encontrei essa proposta para você.",
    "trade_self": "Escolha outro membro para trocar.",
    "trade_already_proposed": "Já existe uma proposta igual pendente.",
    "trade_inbox_limit": "Essa pessoa já tem muitas propostas pendentes.",
    "trade_open_limit": "Você já tem cinco propostas pendentes.",
    "trade_daily_limit": "Você atingiu o limite de oito propostas de hoje.",
    "invalid_trade": "Informe dois enfeites diferentes e uma proposta válida.",
    "santa_not_configured": "O amigo secreto ainda não foi configurado.",
    "santa_enrollment_closed": "As inscrições já encerraram.",
    "santa_not_participant": "Você não está inscrito nesse sorteio.",
    "santa_gifts_closed": "A janela de guardar presentes não está aberta.",
    "santa_already_reserved": "Você já guardou o seu presente.",
    "santa_full": "As inscrições atingiram o limite.",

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
            badges = " · ".join(badge["label"] for badge in p["badges"])
            summary = f"🎄 {status} · ❄️ {p['balance']} Flocos"
            if p["state"] == "active":
                summary += f" · {daily}"
            if badges:
                summary += f"\n🏅 **Suas conquistas:** {badges}"
            await interaction.followup.send(summary, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @natal.command(name="extrato", description="Veja suas últimas movimentações de Flocos em particular")
    async def extrato(interaction: discord.Interaction):
        result=await execute(interaction,SeasonalHistory(store).read,str(interaction.user.id))
        if result is None:
            return
        lines=[f"❄️ **Seu extrato do Natal** · {result['balance']} Flocos"]
        for row in result["entries"]:
            year,month,day=row["day"].split("-")
            lines.append(f"`{day}/{month}` {row['label']} · **{row['amount']:+d}**")
        if len(lines)==1:
            lines.append("Nenhuma movimentação ainda.")
        await interaction.followup.send("\n".join(lines),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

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

    missions = app_commands.Group(name="missoes",description="Missões diárias de Natal",parent=natal)

    @missions.command(name="ver",description="Veja as missões que viram à meia-noite de Brasília")
    async def ver_missoes(interaction: discord.Interaction):
        result = await execute(interaction,SeasonalMissions(store).status,str(interaction.user.id))
        if result:
            if result["state"] != "active":
                text = "As missões ficam disponíveis apenas durante o evento."
            else:
                lines = []
                for entry in result["missions"]:
                    status = "Resgatada" if entry["claimed"] else "Pronta para resgatar" if entry["complete"] else "Pendente"
                    lines.append(f"{entry['label']} · {entry['reward']} ❄️ · {status}")
                text = "\n".join(lines) + "\nUse /natal missoes resgatar para receber os Flocos."
            await interaction.followup.send(text,ephemeral=True)

    @missions.command(name="resgatar",description="Receba os Flocos de uma missão concluída hoje")
    @app_commands.choices(missao=[app_commands.Choice(name=spec[0],value=key) for key,spec in MISSIONS.items()])
    async def resgatar_missao(interaction: discord.Interaction, missao: app_commands.Choice[str]):
        result = await execute(interaction,SeasonalMissions(store).claim,str(interaction.user.id),missao.value)
        if result:
            text = "Você já resgatou essa missão hoje." if result["already_claimed"] else f"❄️ +{result['awarded']} Flocos."
            await interaction.followup.send(text,ephemeral=True)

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
            pages = [""]
            for i in r["items"]:
                line = f"{i['glyph']} **{i['name']}** · {i['rarity']} · {i['price']} ❄️ · `{i['sku']}`"
                if i["stock"] == 0:
                    line += " (esgotado)"
                if len(pages[-1]) + len(line) >= 1750:
                    pages.append("")
                pages[-1] += line + "\n"
            for page in pages:
                await interaction.followup.send(page or "Nenhum enfeite publicado na loja ainda.",
                    ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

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
            app_commands.Choice(name=f"{i['glyph']} {i['name']} · {i['price']} Flocos"[:100], value=i["sku"])
            for i in r["items"] if i["stock"] != 0 and q in (i["sku"] + " " + i["name"]).casefold()
        ][:25]

    @natal.command(name="arvore", description="Veja sua árvore ou visite a de outro membro")
    async def arvore(interaction: discord.Interaction, membro: discord.Member | None = None):
        viewer = str(interaction.user.id)
        owner = membro if membro is not None else interaction.user
        tree = await execute(interaction, SeasonalTrees(store).read, viewer, str(owner.id))
        if tree:
            try:
                portrait = await asyncio.wait_for(owner.display_avatar.with_format("png").with_size(128).read(), 3)
            except (TimeoutError, discord.HTTPException, OSError):
                portrait = None
            png = await asyncio.to_thread(render_tree, tree, owner_name=owner.display_name, owner_avatar=portrait)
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
    @app_commands.describe(entregar_em="Opcional: data futura em AAAA-MM-DD, no horário de Brasília")
    async def presentear(interaction: discord.Interaction, membro: discord.Member, enfeite: str,
                          anonimo: bool = False, entregar_em: str | None = None):
        if membro.bot:
            await interaction.response.send_message("Escolha um membro do evento.", ephemeral=True)
            return
        if entregar_em:
            result = await execute(interaction, SeasonalGiftSchedule(store).reserve, str(interaction.user.id),
                                   str(membro.id),enfeite,str(interaction.id),entregar_em,anonimo)
            if result:
                await interaction.followup.send(
                    f"🎁 Enfeite reservado para {result['day']}. Você pode cancelar no site até a data da entrega.",
                    ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
                )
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

    @natal.command(name="correio", description="Envie um cartão sem DM, para a caixa do evento")
    @app_commands.choices(modelo=[
        app_commands.Choice(name="Nevou", value="neve"),
        app_commands.Choice(name="Toque do MSN", value="msn"),
        app_commands.Choice(name="Presente", value="presente"),
    ])
    async def correio(interaction: discord.Interaction, membro: discord.Member, modelo: app_commands.Choice[str],
                      mensagem: str | None = None, anonimo: bool = False, data: str | None = None):
        if membro.bot:
            await interaction.response.send_message("Escolha um membro do evento.", ephemeral=True)
            return
        result = await execute(interaction, SeasonalMail(store).send, str(interaction.user.id), str(membro.id),
                               modelo.value, mensagem, data, anonimo, str(interaction.id))
        if result:
            await interaction.followup.send(f"💌 Cartão reservado para {result['scheduled_for']} (Brasília).", ephemeral=True)

    @natal.command(name="cartoes", description="Leia seus cartões de Natal")
    async def cartoes(interaction: discord.Interaction):
        result = await execute(interaction, SeasonalMail(store).inbox, str(interaction.user.id))
        if result:
            rows=[]
            for item in result["cards"][:5]:
                source=item["sender"]
                member=interaction.guild.get_member(int(source)) if source else None
                author=discord.utils.escape_markdown(member.display_name)[:45] if member else "Anônimo" if not source else "Membro do MSN"
                rows.append(f"💌 Cartão `{item['id']}` · {author}\n{discord.utils.escape_markdown(item['message'])}")
            text="\n\n".join(rows)[:1850] or "Nenhum cartão ainda."
            await interaction.followup.send(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @natal.command(name="denunciar-cartao", description="Oculte um cartão e encaminhe à moderação")
    async def denunciar_cartao(interaction: discord.Interaction, cartao: app_commands.Range[int, 1, 9007199254740991]):
        result = await execute(interaction, SeasonalMail(store).report, str(interaction.user.id), cartao)
        if result:
            await interaction.followup.send("O cartão saiu da sua caixa e está em revisão.", ephemeral=True)

    @natal.command(name="receber-cartoes", description="Controle se podem enviar novos cartões a você")
    async def receber_cartoes(interaction: discord.Interaction, permitir: bool):
        result=await execute(interaction, SeasonalMail(store).preferences, str(interaction.user.id), permitir)
        if result:
            await interaction.followup.send("Correio habilitado." if result["mail_enabled"] else "Novos cartões bloqueados.",
                                            ephemeral=True)

    santa = SeasonalSecretSanta(store)
    amigo = ChristmasGroup(name="amigo-secreto", description="Inscrição, sorteio e presente do amigo secreto")

    @amigo.command(name="status", description="Veja o calendário e sua participação em privado")
    async def santa_status(interaction: discord.Interaction):
        r = await execute(interaction, santa.status, str(interaction.user.id))
        if not r:
            return
        states = {"enrolling": "Inscrições", "drawn": "Sorteado", "complete": "Revelado", "cancelled": "Cancelado"}
        text = f"🎁 **{states[r['state']]}** · Sorteio: {r['draw_day']} · Revelação: {r['reveal_day']} (Brasília)."
        text += "\nVocê está inscrito." if r["enrolled"] else "\nVocê não está inscrito."
        if r.get("recipient"):
            text += f"\nVocê tirou <@{r['recipient']}>."
        if r.get("reserved"):
            text += f"\nPresente guardado: `{r['reserved']}`."
        if r.get("received"):
            received = r["received"]
            text += f"\nQuem tirou você: <@{received['giver']}>."
            text += f"\nPresente recebido: `{received['sku']}`." if received["sku"] else "\nSem presente reservado."
            if received.get("card"):
                text += f"\n{received['card']}"
        await interaction.followup.send(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @amigo.command(name="inscrever", description="Participe do sorteio; seu par será tratado em privado")
    async def santa_join(interaction: discord.Interaction):
        r = await execute(interaction, santa.enroll, str(interaction.user.id), True)
        if r:
            await interaction.followup.send("🎁 Inscrição confirmada. Consulte o calendário em /natal amigo-secreto status.",
                                            ephemeral=True)

    @amigo.command(name="sair", description="Cancele sua inscrição antes do sorteio")
    async def santa_leave(interaction: discord.Interaction):
        r = await execute(interaction, santa.enroll, str(interaction.user.id), False)
        if r:
            await interaction.followup.send("Sua inscrição está desativada.", ephemeral=True)

    @amigo.command(name="guardar", description="Guarde um enfeite para seu sorteado até o dia da revelação")
    @app_commands.choices(cartao=[app_commands.Choice(name=x.title(), value=x)
                                  for x in ("neve", "msn", "presente")])
    async def santa_gift(interaction: discord.Interaction, enfeite: str, cartao: str | None = None):
        r = await execute(interaction, santa.reserve, str(interaction.user.id),
                          enfeite.lower(), cartao, f"discord-{interaction.id}")
        if r:
            await interaction.followup.send("🎁 Presente guardado para a revelação.", ephemeral=True)

    natal.add_command(amigo)
    trades = SeasonalTrades(store)
    trocar = app_commands.Group(name="trocar", description="Troque enfeites com outro membro", parent=natal)
    trade_states = {"pending":"Pendente","accepted":"Aceita","cancelled":"Cancelada",
                    "declined":"Recusada","expired":"Expirada"}
    async def trade_peer(guild, peer):
        try:
            return not (await guild.fetch_member(int(peer))).bot
        except discord.HTTPException:
            return False

    def trade_line(row, actor, guild):
        peer = row["recipient"] if row["sender"] == actor else row["sender"]
        member = guild.get_member(int(peer))
        def label(value):
            return discord.utils.escape_mentions(discord.utils.escape_markdown(value[:36]))
        name = label(member.display_name if member else "Membro do MSN")
        offered=label(row["offered_name"])
        requested=label(row["requested_name"])
        return f"#{row['id']} · {name} · {offered} → {requested} · {trade_states[row['state']]}"

    @trocar.command(name="ver", description="Veja suas propostas recebidas e enviadas")
    async def ver_trocas(interaction:discord.Interaction):
        actor=str(interaction.user.id)
        rows=await execute(interaction,trades.view,actor)
        if rows:
            def lines(key):
                return "\n".join(trade_line(row,actor,interaction.guild) for row in rows[key][:3]) or "Nenhuma."
            await interaction.followup.send(f"**Recebidas**\n{lines('incoming')}\n\n**Enviadas**\n{lines('outgoing')}\nVeja mais no site do Natal.",
                ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @trocar.command(name="propor", description="Ofereça um enfeite livre por outro")
    async def propor_troca(interaction:discord.Interaction, membro:discord.Member, ofereco:str, quero:str):
        await interaction.response.defer(ephemeral=True,thinking=True)
        if not await trade_peer(interaction.guild,membro.id):
            await interaction.followup.send("Escolha outro membro atual do servidor.",ephemeral=True)
            return
        try:
            row=await asyncio.to_thread(trades.propose,CHRISTMAS,str(interaction.user.id),str(membro.id),ofereco,quero,str(interaction.id))
            message=f"Proposta #{row['id']} registrada. A outra pessoa pode ver em /natal trocar ver e precisa aceitar."
        except SeasonalError as exc:
            message=ERRORS.get(exc.code,"Não consegui criar essa proposta.")
        await interaction.followup.send(message,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @trocar.command(name="responder", description="Aceite, recuse ou cancele pelo número da proposta")
    @app_commands.choices(acao=[app_commands.Choice(name="Aceitar",value="accept"),
        app_commands.Choice(name="Recusar",value="decline"),app_commands.Choice(name="Cancelar",value="cancel")])
    async def responder_troca(interaction:discord.Interaction, proposta:int, acao:app_commands.Choice[str]):
        actor=str(interaction.user.id)
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            if acao.value=="accept":
                peer=await asyncio.to_thread(trades.sender_for_accept,CHRISTMAS,actor,proposta)
                if not await trade_peer(interaction.guild,peer):
                    await interaction.followup.send("A outra pessoa não está disponível no servidor.",ephemeral=True)
                    return
            row=await asyncio.to_thread(trades.decide,CHRISTMAS,actor,proposta,acao.value)
            message=f"Proposta #{row['id']} · {trade_states[row['state']]}."
        except SeasonalError as exc:
            message=ERRORS.get(exc.code,"Não consegui responder a proposta.")
        await interaction.followup.send(message,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    mural_service = getattr(bot, "_christmas_mural", None)
    if mural_service is not None:
        mural = ChristmasGroup(name="mural", description="Moderação: publique e atualize a árvore comunitária")

        @mural.command(name="publicar", description="Publique e fixe o mural da árvore no canal selecionado")
        async def publish_mural(interaction: discord.Interaction, canal: discord.TextChannel):
            if not interaction.permissions.manage_guild:
                await interaction.response.send_message("Só quem gerencia o servidor pode configurar o mural.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                address = await mural_service.publish(canal, interaction.user.id)
                message = f"Mural publicado e fixado: {address}"
            except SeasonalError as exc:
                message = ("Já existe um mural ativo. Desative-o antes de mudar de canal."
                           if exc.code == "mural_already_configured" else "Escolha um canal de texto do servidor do evento.")
            except discord.HTTPException:
                message = "Não consegui publicar e fixar o mural. Confira se a Ayla pode acessar, enviar imagens e fixar no canal."
            await interaction.followup.send(message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

        @mural.command(name="desativar", description="Pare as atualizações e desafixe o mural antigo, sem apagá-lo")
        async def stop_mural(interaction: discord.Interaction):
            if not interaction.permissions.manage_guild:
                await interaction.response.send_message("Só quem gerencia o servidor pode desativar o mural.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                changed = await mural_service.stop(interaction.user.id)
                message = ("Atualizações desativadas. O post antigo não foi apagado."
                           if changed else "Não há mural ativo.")
            except (SeasonalError, discord.HTTPException):
                message = "Não consegui desativar o mural agora. Tente de novo."
            await interaction.followup.send(message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

        natal.add_command(mural)
    bot.tree.add_command(natal)
