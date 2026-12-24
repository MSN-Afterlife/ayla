"""HTTP entry point, isolated synthetic Discord actors and SQLite ledger."""
import asyncio
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import discord
from aiohttp.test_utils import TestClient, TestServer

from bot.config import Settings
from bot.services.staff_dashboard_api import PREFIX, StaffApi, build_staff_api
from bot.services.staff_points import PILOT_GUILD, StaffStore, staff_store_path

OWNER = 100000000000000001
MEMBER = 100000000000000002
OTHER = 100000000000000003
REVIEWER = 100000000000000004
OUTSIDER = 100000000000000005
BOT = 100000000000000006
REVIEWER2 = 100000000000000007
ROLE = 100000000000000010
OTHER_ROLE = 100000000000000011
MANAGED = 100000000000000012
KEY = "synthetic-staff-test-credential_" * 2


def evidence(n, guild=PILOT_GUILD):
    return f"https://discord.com/channels/{guild}/100000000000000099/{200000000000000000+n}"


class FakeRole:
    def __init__(self, guild, role_id, *, name="Mesmo nome", managed=False):
        self.guild = guild
        self.id = role_id
        self.name = name
        self.managed = managed

    def is_default(self):
        return self.id == self.guild.id


class FakeGuild:
    def __init__(self, guild_id=PILOT_GUILD):
        self.id = guild_id
        self.owner_id = OWNER
        self.unavailable = False
        self.roles = [FakeRole(self, guild_id),FakeRole(self, ROLE),FakeRole(self, OTHER_ROLE),FakeRole(self,MANAGED,managed=True)]
        self.members = {}
        self.exception = None
        self.fetches = []

    def add(self, member_id, role_ids=(), *, bot=False, admin=False):
        self.members[member_id] = SimpleNamespace(id=member_id, guild=self, bot=bot,
          roles=[role for role in self.roles if role.id in role_ids],guild_permissions=discord.Permissions(administrator=admin))

    async def fetch_member(self, member_id):
        self.fetches.append(member_id)
        if self.exception:
            raise self.exception
        if member_id not in self.members:
            raise discord.NotFound(SimpleNamespace(status=404,reason="missing"), "missing")
        return self.members[member_id]


class StaffDashboardApiTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = StaffStore(Path(self.tmp.name)/"ledger.sqlite3")
        self.guild = FakeGuild()
        self.guild.add(OWNER,admin=True)
        self.guild.add(MEMBER,[ROLE])
        self.guild.add(OTHER,[ROLE])
        self.guild.add(REVIEWER)
        self.guild.add(REVIEWER2)
        self.guild.add(OUTSIDER,[OTHER_ROLE],admin=True)
        self.guild.add(BOT,[ROLE],bot=True)
        self.ready = True
        self.cached = self.guild
        self.fresh = self.guild
        self.fresh_calls = []

        async def fetch(guild_id):
            self.fresh_calls.append(guild_id)
            return self.fresh

        self.api = StaffApi(environment="staging",key=KEY,port=8093,store=self.store,
                            is_ready=lambda:self.ready,get_guild=lambda _id:self.cached,fetch_guild=fetch)
        self.client = TestClient(TestServer(self.api.create_app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.store.set_role(PILOT_GUILD,"DEV",ROLE)
        self.store.set_reviewer(PILOT_GUILD,REVIEWER,True)

    async def post(self, route, actor=MEMBER, guild=PILOT_GUILD, key=KEY, **fields):
        headers = {} if key is None else {"Authorization":"Bearer "+key}
        return await self.client.post(PREFIX+"/"+route,headers=headers,
            json={"actor_id":str(actor),"guild_id":str(guild),**fields})

    async def data(self, route, status=200, actor=MEMBER, **fields):
        response = await self.post(route,actor,**fields)
        payload = await response.json()
        self.assertEqual(response.status,status,payload)
        self.assertEqual(response.headers["Cache-Control"],"private, no-store")
        self.assertNotIn("Access-Control-Allow-Origin",response.headers)
        return payload

    async def register(self, actor=MEMBER, n=1, **override):
        return await self.data("register",actor=actor,**{"code":"DEV","tier":2,"evidence":evidence(n),"detail":"Entrega de teste",**override})

    async def review(self, event, actor=REVIEWER, status=200, **override):
        return await self.data("review",status,actor,**{"event_id":event,"decision":"approve","tier":2,"impact":5,
            "impact_verified":True,"reason":"Impacto 5 comprovado na evidência",**override})

    async def test_current_membership_and_exact_role_not_admin_or_name(self):
        payload = await self.data("overview")
        self.assertEqual(payload["capabilities"],{"view":True,"register":True,"review":False,"configure":False})
        self.assertEqual(payload["assigned_codes"],["DEV"])
        self.assertEqual(len(payload["roles"]),17)
        self.assertEqual(sum(r["scoreable"] for r in payload["roles"]),15)
        self.assertEqual(payload["levels"][-1],{"level":10,"xp":5000})
        self.assertEqual(payload["progress"],[{"code":"DEV","xp":0,"level":0,"next_level_xp":500}])
        self.assertEqual(payload["config"],None)
        self.assertEqual(payload["leadership"],[])
        # Same name and Administrator do not convey staff authority.
        await self.data("overview",403,OUTSIDER)
        await self.data("overview",403,BOT)
        self.guild.members[MEMBER].roles=[]
        await self.data("overview",403,MEMBER)
        self.guild.add(MEMBER,[ROLE])
        del self.guild.members[MEMBER]
        await self.data("overview",403,MEMBER)
        self.guild.add(MEMBER,[ROLE])
        self.guild.members[MEMBER].guild=FakeGuild(123456789012345678)
        await self.data("overview",403,MEMBER)

    async def test_n1_requires_500_approved_xp_and_reversal_recalculates(self):
        for i in range(12):
            event = await self.register(n=i+1, tier=3)
            await self.review(event["id"], tier=3, impact=10)
        self.assertEqual((await self.data("overview"))["progress"],
                         [{"code":"DEV","xp":480,"level":0,"next_level_xp":500}])
        event = await self.register(n=13)
        self.assertEqual((await self.data("overview"))["progress"][0]["level"], 0)
        await self.review(event["id"])
        self.assertEqual((await self.data("overview"))["progress"],
                         [{"code":"DEV","xp":500,"level":1,"next_level_xp":1000}])
        self.assertEqual((await self.data("rank",code="DEV",period="all"))["self"], {"xp":500,"level":1})
        await self.data("reverse",actor=REVIEWER,event_id=event["id"],reason="Correção")
        self.assertEqual((await self.data("overview"))["progress"][0]["level"], 0)

    async def test_private_key_body_limits_scope_and_indeterminate_discord(self):
        for key in (None,"x"*43):
            await self.data("overview",401,key=key)
        await self.data("overview",403,guild=123456789012345678)
        await self.data("overview",400,guild="0"+str(PILOT_GUILD))
        await self.data("overview",400,actor=1)
        await self.data("overview",400,unexpected="field")
        duplicate='{"actor_id":"'+str(MEMBER)+'","guild_id":"'+str(PILOT_GUILD)+'","guild_id":"'+str(PILOT_GUILD)+'"}'
        headers={"Authorization":"Bearer "+KEY,"Content-Type":"application/json"}
        self.assertEqual((await self.client.post(PREFIX+"/overview",headers=headers,data=duplicate)).status,400)
        self.assertEqual((await self.client.post(PREFIX+"/overview",headers=headers,data="x"*9000)).status,413)
        self.assertEqual((await self.client.get(PREFIX+"/overview",headers=headers)).status,405)
        self.assertEqual(self.fresh_calls,[])
        self.ready=False
        await self.data("overview",503)
        self.ready=True
        self.cached=None
        await self.data("overview",403)
        self.cached=self.guild
        self.cached.unavailable=True
        await self.data("overview",503)
        self.cached.unavailable=False
        self.fresh=FakeGuild(123456789012345678)
        await self.data("overview",503)
        self.fresh=self.guild
        self.guild.exception=discord.HTTPException(SimpleNamespace(status=503,reason="down"),"down")
        await self.data("overview",503)

    async def test_shared_ledger_register_dedup_review_and_reverse(self):
        created = await self.register()
        self.assertEqual(created,{"id":"1","created":True,"suggested":15})
        self.assertEqual(await self.register(evidence=evidence(1)+"/"),{"id":"1","created":False,"suggested":15})
        await self.data("register",409,OTHER,code="DEV",tier=2,evidence=evidence(1),detail="Outra")
        await self.data("register",400,code="DEV",tier=True,evidence=evidence(2),detail="Inválida")
        await self.data("register",400,code="DEV",tier=1,evidence=evidence(2,guild=123456789012345678),detail="Outro servidor")
        await self.data("register",403,REVIEWER,code="DEV",tier=2,evidence=evidence(2),detail="Liderança")
        self.assertEqual(self.store.balance(PILOT_GUILD,MEMBER,"DEV"),0)
        self.assertEqual((await self.data("rank",code="DEV",period="monthly"))["entries"],[])
        self.assertEqual((await self.data("queue",actor=REVIEWER,cursor=None))["events"][0]["status"],"pending")
        await self.review(created["id"],REVIEWER,status=400,impact_verified=False)
        await self.review(created["id"],status=400,impact=7)
        await self.review(created["id"],status=400,reason=" ")
        self.assertEqual(await self.review(created["id"]),{"points":20})
        await self.review(created["id"],status=409)
        self.assertEqual(self.store.balance(PILOT_GUILD,MEMBER,"DEV"),20)
        rank=await self.data("rank",actor=REVIEWER,code="DEV",period="all")
        self.assertEqual(rank["entries"],[{"member_id":str(MEMBER),"xp":20,"level":0,"position":1}])
        self.assertEqual((await self.data("event",event_id=created["id"]))["event"]["points"],20)
        self.assertEqual(await self.data("reverse",actor=REVIEWER,event_id=created["id"],reason="Atribuição corrigida"),{"points":20})
        await self.data("reverse",409,REVIEWER,event_id=created["id"],reason="Repetido")
        self.assertEqual(self.store.balance(PILOT_GUILD,MEMBER,"DEV"),0)
        event=(await self.data("event",event_id=created["id"]))["event"]
        self.assertEqual((event["status"],event["points"],event["reversal_reason"]),("reversed",20,"Atribuição corrigida"))
        leadership=(await self.data("overview",actor=REVIEWER))["leadership"]
        self.assertEqual(next(r for r in leadership if r["code"]=="DEV"),{"code":"DEV","members":1,"pending":0,"approved":0,"rejected":0,"reversed":1,"xp":0})

    async def test_privacy_reviewer_revocation_self_review_and_cross_guild(self):
        event=(await self.register())["id"]
        self.assertEqual((await self.data("event",event_id=event))["event"]["member_id"],str(MEMBER))
        await self.data("event",404,OTHER,event_id=event)
        await self.data("event",404,OWNER,event_id=event)
        await self.data("queue",403,OTHER,cursor=None)
        await self.data("history",403,OWNER,scope="team",cursor=None)
        await self.data("review",403,OTHER,event_id=event,decision="approve",tier=2,impact=0,impact_verified=False,reason="Não sou revisor")
        self.store.set_reviewer(PILOT_GUILD,MEMBER,True)
        await self.review(event,actor=MEMBER,status=403)
        self.store.set_reviewer(PILOT_GUILD,MEMBER,False)
        self.store.set_reviewer(PILOT_GUILD,REVIEWER,False)
        await self.data("queue",403,REVIEWER,cursor=None)
        await self.review(event,status=403)
        foreign=123456789012345678
        self.store.set_role(foreign,"DEV",ROLE)
        foreign_id,_,_=self.store.register(foreign,MEMBER,{ROLE},"DEV",2,evidence(10,foreign),"Outro servidor")
        await self.data("event",404,MEMBER,event_id=str(foreign_id))
        self.assertEqual(len((await self.data("history",scope="self",cursor=None))["events"]),1)

    async def test_configuration_is_owner_only_exact_roles_and_human_members(self):
        initial=(await self.data("overview",actor=OWNER))
        self.assertEqual(initial["config"]["reviewer_ids"],[str(REVIEWER)])
        self.assertEqual({r["id"] for r in initial["config"]["roles"]},{str(ROLE),str(OTHER_ROLE)})
        await self.data("configure-role",403,OUTSIDER,code="ART",role_id=str(OTHER_ROLE))
        await self.data("configure-role",403,OWNER,code="ART",role_id=str(MANAGED))
        await self.data("configure-role",403,OWNER,code="ART",role_id=str(PILOT_GUILD))
        await self.data("configure-role",409,OWNER,code="ART",role_id=str(ROLE))
        await self.data("configure-role",400,OWNER,code="TL",role_id=str(OTHER_ROLE))
        await self.data("configure-role",actor=OWNER,code="ART",role_id=str(OTHER_ROLE))
        await self.data("configure-role",actor=OWNER,code="ART",role_id=str(OTHER_ROLE))
        await self.data("configure-reviewer",403,OWNER,member_id=str(BOT),enabled=True)
        await self.data("configure-reviewer",403,OWNER,member_id="111111111111111111",enabled=True)
        await self.data("configure-reviewer",actor=OWNER,member_id=str(REVIEWER2),enabled=True)
        self.assertTrue((await self.data("overview",actor=REVIEWER2))["capabilities"]["review"])
        del self.guild.members[REVIEWER2]
        await self.data("configure-reviewer",actor=OWNER,member_id=str(REVIEWER2),enabled=False)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM staff_config_audit").fetchone()[0],3)
        await self.register()
        await self.data("configure-role",409,OWNER,code="DEV",role_id=str(OTHER_ROLE))

    async def test_paginated_history_and_queue_and_conflicting_concurrent_review(self):
        for n in range(1,28):
            self.store.register(PILOT_GUILD,MEMBER,{ROLE},"DEV",2,evidence(n),"Entrega")
        overview=await self.data("overview")
        self.assertEqual(len(overview["history"]),25)
        self.assertEqual(overview["history"][0]["id"],"27")
        self.assertEqual(overview["history_next_cursor"],"3")
        next_history=await self.data("history",scope="self",cursor="3")
        self.assertEqual([e["id"] for e in next_history["events"]],["2","1"])
        self.assertIsNone(next_history["next_cursor"])
        queue=await self.data("queue",actor=REVIEWER,cursor=None)
        self.assertEqual(len(queue["events"]),25)
        self.assertEqual(queue["next_cursor"],"25")
        self.assertEqual([e["id"] for e in (await self.data("queue",actor=REVIEWER,cursor="25"))["events"]],["26","27"])
        self.store.set_reviewer(PILOT_GUILD,REVIEWER2,True)
        async def approve(actor):
            return await self.post("review",actor,event_id="1",decision="approve",tier=3,impact=10,
                                   impact_verified=True,reason="Entrega comprovada")
        results=await asyncio.gather(approve(REVIEWER),approve(REVIEWER2))
        self.assertEqual(sorted(r.status for r in results),[200,409])
        self.assertEqual(self.store.balance(PILOT_GUILD,MEMBER,"DEV"),40)
        await self.review("2",decision="reject",tier=None,impact=None,impact_verified=False,reason="Sem validação")
        own=(await self.data("event",event_id="2"))["event"]
        self.assertEqual((own["status"],own["points"]),("rejected",0))
        # Month ordering comes from the registration month; level is accumulated.
        await self.review("3",tier=3,impact=10)
        with self.store.connection(True) as db:
            db.execute("UPDATE staff_event SET month=? WHERE guild=? AND id=?", ("2000-01",PILOT_GUILD,1))
        rank=await self.data("rank",code="DEV",period="monthly")
        self.assertEqual(rank["entries"][0]["xp"],40)
        self.assertEqual(rank["entries"][0]["level"],0)
        self.assertEqual(rank["self"],{"xp":80,"level":0})


class ConfigurationTest(unittest.TestCase):
    def test_default_disabled_production_disabled_and_dedicated_credential(self):
        settings=Settings(discord_token="other-credential",environment="staging")
        bot=SimpleNamespace(is_ready=lambda:False,get_guild=lambda _id:None,fetch_guild=None)
        self.assertIsNone(build_staff_api(settings,bot))
        enabled=replace(settings,staff_api_enabled=True,staff_api_key=KEY,staff_api_port=8093)
        self.assertIsNone(build_staff_api(replace(enabled,environment="production"),bot))
        with self.assertRaises(ValueError):
            build_staff_api(replace(enabled,site_api_key=KEY),bot)
        with self.assertRaises(ValueError):
            build_staff_api(replace(enabled,staff_api_port=8090),bot)
        with self.assertRaises(ValueError):
            build_staff_api(replace(enabled,staff_api_key="short"),bot)
        with TemporaryDirectory() as tmp:
            configured=replace(enabled,levels_database_path=str(Path(tmp)/"levels.sqlite3"))
            api=build_staff_api(configured,bot)
            self.assertEqual(api._dashboard.store.path,staff_store_path(configured.levels_database_path))
            self.assertFalse(api._dashboard.store.path.exists())

    def test_both_optional_modules_mount_distinct_paths_and_keys(self):
        bot=SimpleNamespace(is_ready=lambda:False,get_guild=lambda _id:None,fetch_guild=None)
        with TemporaryDirectory() as tmp:
            settings=Settings(discord_token="other-credential",environment="staging",
                staff_api_enabled=True,staff_api_key=KEY,staff_api_port=8093,
                onboarding_api_enabled=True,onboarding_api_key="o"*43,
                miniplayer_api_enabled=True,miniplayer_api_key="m"*43,miniplayer_guild_id=PILOT_GUILD,
                levels_database_path=str(Path(tmp)/"levels.sqlite3"))
            api=build_staff_api(settings,bot)
            paths={route.resource.canonical for route in api.create_app().router.routes()}
            self.assertIn("/internal/v1/onboarding/preview",paths)
            self.assertIn("/internal/v1/onboarding/apply",paths)
            self.assertIn("/internal/v1/miniplayer/status",paths)
            self.assertIn("/internal/v1/miniplayer/control",paths)
            with self.assertRaises(ValueError):
                build_staff_api(replace(settings,miniplayer_api_key=settings.onboarding_api_key),bot)
