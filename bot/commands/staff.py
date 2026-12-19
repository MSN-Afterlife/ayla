"""Staff pilot commands: install only in the approved staging guild."""
import asyncio
from pathlib import Path
import sqlite3

import discord
from discord import app_commands

from bot.services.staff_points import BRT, RULES, StaffError, StaffStore, level_for, now

PILOT_GUILD = 1472950966113276068
TIERS = [app_commands.Choice(name=name,value=n) for n,name in enumerate(("Pequena", "Completa", "Complexa"),1)]
IMPACTS = [app_commands.Choice(name=name,value=n) for n,name in ((0,"Sem bônus"),(5,"Efeito útil"),(10,"Efeito relevante"))]


def setup_staff_commands(bot, settings):
    if settings.environment != "staging":
        return
    store = StaffStore(Path(settings.levels_database_path).with_name("staff_points_staging.sqlite3"))
    group = app_commands.Group(name="staff", description="Piloto de contribuições da staff")

    async def invoke(interaction, run, *, owner=False):
        guild = interaction.guild
        member = interaction.user
        if (
            guild is None or guild.id != PILOT_GUILD or interaction.guild_id != PILOT_GUILD
            or not isinstance(member, discord.Member) or member.bot
            or (owner and guild.owner_id != member.id)
        ):
            await interaction.response.send_message("Operação não autorizada neste servidor.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await asyncio.to_thread(run,guild,member)
        except StaffError as exc:
            result = str(exc)
        except sqlite3.Error:
            result = "O registro de staff está temporariamente indisponível. Nenhum resultado foi confirmado."
        await interaction.followup.send(result, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    async def codes(interaction: discord.Interaction, current: str):
        if interaction.guild_id != PILOT_GUILD:
            return []
        return [app_commands.Choice(name=c,value=c) for c in RULES if current.upper() in c]

    def role_ids(member):
        return {r.id for r in member.roles}

    def rank_access(g,m):
        if m.id == g.owner_id or role_ids(m) & set(store.configured_roles(g.id).values()):
            return
        raise StaffError("O ranking é restrito à staff configurada neste servidor.")

    @group.command(name="cargo", description="Vincula o ID de um cargo do Discord a uma regra da staff")
    @app_commands.autocomplete(codigo=codes)
    async def map_role(interaction: discord.Interaction, codigo: str, cargo: discord.Role):
        def run(g,m):
            if cargo.guild.id != g.id or cargo.is_default() or cargo.managed:
                raise StaffError("Escolha um cargo comum deste servidor.")
            store.set_role(g.id,codigo,cargo.id)
            return "Vínculo salvo para " + codigo.strip().upper() + "."
        await invoke(interaction,run,owner=True)

    @group.command(name="revisor", description="Autoriza ou remove a revisão para um usuário específico")
    async def reviewer(interaction: discord.Interaction, membro: discord.Member, habilitar: bool):
        def run(g,m):
            if membro.bot or membro.guild.id != g.id:
                raise StaffError("Escolha um membro humano deste servidor.")
            store.set_reviewer(g.id,membro.id,habilitar)
            return "Revisor habilitado." if habilitar else "Revisor removido."
        await invoke(interaction,run,owner=True)

    @group.command(name="registrar", description="Registra entrega para revisão; não altera o rank")
    @app_commands.autocomplete(codigo=codes)
    @app_commands.choices(faixa=TIERS)
    async def submit(interaction: discord.Interaction, codigo: str, faixa: int, evidencia: str, resultado: str):
        def run(g,m):
            uid,created,suggested = store.register(g.id,m.id,role_ids(m),codigo,faixa,evidencia,resultado)
            action = "registrado" if created else "já registrado"
            return f"#{uid} {action}. Base provisória: {suggested} pontos. Só a aprovação entra no rank."
        await invoke(interaction,run)

    @group.command(name="fila", description="Lista registros em revisão para os revisores")
    async def queue(interaction: discord.Interaction):
        def run(g,m):
            rows = store.pending(g.id,m.id)
            return "\n".join(f"#{r['id']} · {r['code']} · sugerido {r['suggested']}" for r in rows) or "Nenhuma entrega pendente."
        await invoke(interaction,run)

    @group.command(name="ver", description="Consulta a evidência de um registro, em resposta privada")
    async def detail(interaction: discord.Interaction, registro: int):
        def run(g,m):
            row = store.event(g.id,m.id,registro)
            description = discord.utils.escape_markdown(row["detail"])
            return f"#{registro} · {row['code']} · autor <@{row['member']}> · sugestão {row['suggested']}\n{description}\n<{row['evidence']}>"
        await invoke(interaction,run)

    @group.command(name="aprovar", description="Aprova a faixa e o bônus comprovado para um registro")
    @app_commands.choices(faixa=TIERS, impacto=IMPACTS)
    async def approve(interaction: discord.Interaction, registro: int, faixa: int, impacto: int, motivo: str):
        def run(g,m):
            value = store.review(g.id,m.id,registro,faixa,impacto,motivo)
            return f"#{registro} aprovado: {value} pontos."
        await invoke(interaction,run)

    @group.command(name="rejeitar", description="Encerra a revisão sem conceder pontos")
    async def reject(interaction: discord.Interaction, registro: int, motivo: str):
        def run(g,m):
            store.review(g.id,m.id,registro,1,0,motivo,reject=True)
            return f"#{registro} rejeitado sem pontos."
        await invoke(interaction,run)

    @group.command(name="estornar", description="Estorna pontos sem apagar a decisão anterior")
    async def reverse(interaction: discord.Interaction, registro: int, motivo: str):
        def run(g,m):
            value = store.reverse(g.id,m.id,registro,motivo)
            return f"#{registro} estornado: −{value} pontos."
        await invoke(interaction,run)

    @group.command(name="rank", description="Ranking privado por cargo, acumulado ou deste mês")
    @app_commands.autocomplete(codigo=codes)
    async def rank(interaction: discord.Interaction, codigo: str, mensal: bool = False):
        def run(g,m):
            rank_access(g,m)
            month = now().astimezone(BRT).strftime("%Y-%m") if mensal else None
            rows = store.rank(g.id,codigo,month)
            if not rows:
                return "Nenhum ponto aprovado neste recorte."
            lines = [f"**{codigo.strip().upper()} · {month or 'acumulado'}**"]
            prev, position = None, 0
            for index,row in enumerate(rows[:15],1):
                if row["xp"] != prev:
                    prev,position = row["xp"],index
                lines.append(f"{position}. <@{row['member']}> · {row['xp']} XP")
            xp = store.balance(g.id,m.id,codigo)
            lines.append(f"Você: {xp} XP acumulado · N{level_for(xp)}")
            return "\n".join(lines)
        await invoke(interaction,run)

    @group.command(name="regras", description="Consulta as faixas de pontuação de um cargo")
    @app_commands.autocomplete(codigo=codes)
    async def rules(interaction: discord.Interaction, codigo: str):
        def run(g,m):
            rank_access(g,m)
            code = codigo.strip().upper()
            if code not in RULES:
                raise StaffError("Esse cargo não pontua no piloto.")
            return "\n".join(f"{value} pontos · {label}" for value,label in zip((5,15,30),RULES[code]) if label)
        await invoke(interaction,run)

    bot.tree.add_command(group, guild=discord.Object(id=PILOT_GUILD))
