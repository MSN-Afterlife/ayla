import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import discord
from discord.ext import commands
import pytest

from bot.commands.staff import PILOT_GUILD, setup_staff_commands
from bot.services.staff_points import LEVELS, RULES, StaffError, StaffStore, level_for, normalize_evidence, score


def disc(guild=PILOT_GUILD, post=1582908504979804384):
    return f"https://discord.com/channels/{guild}/1582908504979804383/{post}"


@pytest.fixture
def staff(tmp_path):
    s = StaffStore(tmp_path / "private-staff.sqlite3")
    s.set_role(PILOT_GUILD,"DEV",30)
    s.set_reviewer(PILOT_GUILD,20,True)
    return s


def test_all_tiers_and_exactly_10_levels():
    assert LEVELS == (500,1000,1500,2000,2500,3000,3500,4000,4500,5000)
    for n, limit in enumerate(LEVELS,1):
        assert level_for(limit) == n
        assert level_for(limit-1) == n-1
    assert level_for(0) == 0
    assert level_for(-1) == 0
    assert level_for(99999) == 10
    assert len(RULES) == 15
    assert score("DEV",3,10) == 40
    for code,tier in [("TL",1),("SYS",2),("PTN",1),("VCE",3)]:
        with pytest.raises(StaffError):
            score(code,tier,0)


def test_pending_approval_reverse_and_guild_partition(staff):
    event,created,points = staff.register(PILOT_GUILD,10,{30},"DEV",2,disc(),"Teste e entrega")
    assert (created,points) == (True,15)
    assert staff.balance(PILOT_GUILD,10,"DEV") == 0
    assert staff.rank(PILOT_GUILD,"DEV") == []
    assert staff.pending(PILOT_GUILD,20)[0]["id"] == event
    assert staff.event(PILOT_GUILD,20,event)["evidence"] == disc()
    other = 1582908504979804383
    staff.set_reviewer(other,20,True)
    with pytest.raises(StaffError):
        staff.review(other,20,event,2,5,"Sem acesso")
    assert staff.review(PILOT_GUILD,20,event,2,5,"Efeito útil comprovado") == 20
    assert staff.pending(PILOT_GUILD,20) == []
    assert staff.rank(PILOT_GUILD,"DEV","1900-01") == []
    assert staff.rank(PILOT_GUILD,"DEV")[0]["xp"] == 20
    assert staff.balance(other,10,"DEV") == 0
    assert staff.reverse(PILOT_GUILD,20,event,"Erro de atribuição") == 20
    assert staff.rank(PILOT_GUILD,"DEV") == []
    with pytest.raises(StaffError):
        staff.reverse(PILOT_GUILD,20,event,"Não pode repetir")


def test_authorization_dedup_and_no_self_review(staff):
    with pytest.raises(StaffError):
        staff.register(PILOT_GUILD,10,set(),"DEV",2,disc(),"Sem cargo")
    with pytest.raises(StaffError):
        staff.register(PILOT_GUILD,20,{30},"DEV",2,disc(),"Liderança não pontua")
    event,_,_ = staff.register(PILOT_GUILD,10,{30},"DEV",2,disc(),"Resultado")
    assert staff.register(PILOT_GUILD,10,{30},"DEV",2,disc()+"/","Resultado novamente") == (event,False,15)
    with pytest.raises(StaffError):
        staff.register(PILOT_GUILD,11,{30},"DEV",2,disc(),"Não duplicar")
    with pytest.raises(StaffError):
        staff.event(PILOT_GUILD,10,event)
    with pytest.raises(StaffError):
        staff.set_role(PILOT_GUILD,"DEV",31)
    staff.set_reviewer(PILOT_GUILD,10,True)
    with pytest.raises(StaffError, match="própria"):
        staff.review(PILOT_GUILD,10,event,2,0,"Não aprovar")
    staff.set_reviewer(PILOT_GUILD,10,False)
    assert staff.review(PILOT_GUILD,20,event,2,0,"Evidência insuficiente",reject=True) == 0
    assert staff.balance(PILOT_GUILD,10,"DEV") == 0


def test_concurrent_review_never_credits_twice(staff):
    event,_,_ = staff.register(PILOT_GUILD,10,{30},"DEV",2,disc(),"Resultado")
    staff.set_reviewer(PILOT_GUILD,21,True)
    def run(member):
        try:
            return staff.review(PILOT_GUILD,member,event,2,10,"Resultado confirmado")
        except StaffError:
            return 0
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(run,(20,21))) == [0,25]
    assert staff.balance(PILOT_GUILD,10,"DEV") == 25


def test_evidence_validation():
    assert normalize_evidence("https://github.com/msn-afterlife/ayla/pull/68/",PILOT_GUILD) == "https://github.com/MSN-Afterlife/ayla/pull/68"
    for evidence in (disc(1582908504979804383),disc()+"?token=x","https://discord.com@notdiscord.example/channels/x","http://github.com/MSN-Afterlife/ayla/pull/68","https://github.com/other/ayla/pull/68"):
        with pytest.raises(StaffError):
            normalize_evidence(evidence,PILOT_GUILD)


def test_discord_group_exists_only_in_staging_guild(tmp_path):
    async def run():
        other = discord.Object(id=1582908504979804383)
        guild = discord.Object(id=PILOT_GUILD)
        async with commands.Bot(command_prefix="!",intents=discord.Intents.none()) as bot:
            setup_staff_commands(bot,SimpleNamespace(environment="production",levels_database_path=tmp_path/"levels.sqlite3"))
            assert bot.tree.get_command("staff",guild=guild) is None
            setup_staff_commands(bot,SimpleNamespace(environment="staging",levels_database_path=tmp_path/"levels.sqlite3"))
            assert bot.tree.get_command("staff") is None
            assert bot.tree.get_command("staff",guild=other) is None
            # Normal startup copies the global commands; it must keep the local group.
            bot.tree.copy_global_to(guild=guild)
            command_group = bot.tree.get_command("staff",guild=guild)
            assert set(c.name for c in command_group.commands) == {
                "cargo","revisor","registrar","fila","ver","aprovar","rejeitar","estornar","rank","regras",
            }
            assert not (tmp_path/"staff_points_staging.sqlite3").exists()
    asyncio.run(run())
