"""HTTP contract against synthetic Discord and private SQLite stores."""
import asyncio
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
from unittest.mock import patch
import unittest

import discord
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from bot.config import Settings
from bot.services.onboarding import Onboarding, Journal, TEMPLATE, PREFIX, build_onboarding
from bot.services.staff_points import StaffStore,PILOT_GUILD,RULES

OWNER=100000000000000100
ADMIN=100000000000000101
NORMAL=100000000000000102
BOT=100000000000000103
EXISTING=100000000000000104
KEY="onboarding-test-secret-only-"*2

class Role:
    def __init__(self,guild,id,name,permissions=0,managed=False,position=1):
        self.guild,self.id,self.name,self.permissions,self.managed,self.position=guild,id,name,discord.Permissions(permissions),managed,position
    def is_default(self):
        return self.id==self.guild.id

class Channel:
    def __init__(self,guild,id,name,kind,overwrites=None,category=None):
        self.guild,self.id,self.name,self.type=guild,id,name,kind
        self.overwrites=overwrites or {}
        self.category_id=category.id if category else None

class Member:
    def __init__(self,guild,id,perms,bot=False):
        self.guild,self.id,self.guild_permissions,self.bot=guild,id,perms,bot
        self.top_role=SimpleNamespace(position=10)

class Guild:
    def __init__(self):
        self.id=PILOT_GUILD
        self.owner_id=OWNER
        self.unavailable=False
        self.default_role=Role(self,self.id,'@everyone',position=0)
        self.roles=[self.default_role,Role(self,EXISTING,'Existing SUP')]
        self.channels=[]
        self.members={
          OWNER:Member(self,OWNER,discord.Permissions.all()),
          ADMIN:Member(self,ADMIN,discord.Permissions.all()),
          NORMAL:Member(self,NORMAL,discord.Permissions.none()),
          BOT:Member(self,BOT,discord.Permissions.all(),True),
        }
        self.calls=[]
        self.fail_on=None
        self.hook=None
        self.seq=200000000000000000
    async def fetch_member(self,id):
        if id not in self.members:
            raise discord.NotFound(SimpleNamespace(status=404,reason='missing'),'missing')
        return self.members[id]
    async def fetch_channels(self):return list(self.channels)
    def next_id(self): self.seq+=1;return self.seq
    async def create_role(self,name,permissions,hoist,mentionable,reason):
        self.calls.append(('role',name))
        assert permissions.value==0 and not hoist and not mentionable and reason
        obj=Role(self,self.next_id(),name,permissions.value)
        self.roles.append(obj)
        if self.hook:self.hook(self,'role',name)
        if self.fail_on==name:raise TimeoutError
        return obj
    async def create_category(self,name,overwrites,reason):
        return await self._create_channel(name,discord.ChannelType.category,overwrites,None)
    async def create_text_channel(self,name,category,overwrites,reason):
        return await self._create_channel(name,discord.ChannelType.text,overwrites,category)
    async def create_voice_channel(self,name,category,overwrites,reason):
        return await self._create_channel(name,discord.ChannelType.voice,overwrites,category)
    async def _create_channel(self,name,kind,overwrites,category):
        self.calls.append((kind.name,name))
        assert overwrites[self.default_role].view_channel is False
        assert overwrites[self.members[BOT]].view_channel is True
        assert len(overwrites)==2
        obj=Channel(self,self.next_id(),name,kind,overwrites,category)
        self.channels.append(obj)
        if self.hook:self.hook(self,kind.name,name)
        if self.fail_on==name:raise TimeoutError
        return obj

class FakeBot:
    def __init__(self,guild):
        self.guild=guild
        self.user=SimpleNamespace(id=BOT)
    def is_ready(self):return True
    def get_guild(self,id):return self.guild if id==self.guild.id else None
    async def fetch_guild(self,id):return self.guild

class OnboardingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=StaffStore(Path(self.tmp.name)/"staff.sqlite3")
        self.journal=Journal(Path(self.tmp.name)/"onboarding.sqlite3")
        self.guild=Guild()
        self.service=Onboarding(bot=FakeBot(self.guild),key=KEY,store=self.store,journal=self.journal)
        app=web.Application(client_max_size=8192)
        self.service.mount(app)
        self.client=TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def post(self,op,actor=OWNER,extra=None,key=KEY,guild=PILOT_GUILD):
        return await self.client.post(PREFIX+'/'+op,json={"guild_id":str(guild),"actor_id":str(actor),**(extra or {})},headers={"Authorization":"Bearer "+key})

    async def preview(self,actor=OWNER):
        r=await self.post('preview',actor)
        self.assertEqual(r.status,200)
        return await r.json()

    async def apply(self,token,actor=OWNER,status=202):
        r=await self.post('apply',actor,{"token":token})
        self.assertEqual(r.status,status)

    async def wait(self):
        await asyncio.wait_for(asyncio.shield(self.service._task),5)

    async def test_off_and_distinct_key(self):
        settings=Settings(discord_token="fixture",environment="staging",staff_api_enabled=True,staff_api_key=KEY)
        self.assertIsNone(build_onboarding(settings,FakeBot(self.guild),self.store))
        self.assertIsNone(build_onboarding(replace(settings,environment="production",onboarding_api_enabled=True,onboarding_api_key=KEY),FakeBot(self.guild),self.store))
        with self.assertRaises(ValueError):build_onboarding(replace(settings,onboarding_api_enabled=True,onboarding_api_key=KEY),FakeBot(self.guild),self.store)

    async def test_preview_has_no_changes_exact_actor_guild_auth(self):
        for actor,expected in [(NORMAL,403),(OWNER,200),(ADMIN,200)]:
            r=await self.post('preview',actor)
            self.assertEqual(r.status,expected)
        self.assertEqual((await self.post('preview',guild=PILOT_GUILD+1)).status,403)
        self.assertEqual((await self.post('preview',key='x'*45)).status,401)
        self.assertEqual((await self.post('preview',extra={'role_id':str(EXISTING)})).status,400)
        r=await self.client.post(PREFIX+'/preview',data=json.dumps({"guild_id":str(PILOT_GUILD),"actor_id":str(OWNER)})[:-1]+',"actor_id":"'+str(ADMIN)+'"}',
                                 headers={"Authorization":"Bearer "+KEY,"Content-Type":"application/json"})
        self.assertEqual(r.status,400)
        self.assertEqual(self.guild.calls,[])
        self.assertEqual(self.journal.rows(),{})

    async def test_owner_complete_idempotent_preserves_exact_mapping(self):
        self.store.set_role(PILOT_GUILD,'SUP',EXISTING,actor=OWNER)
        p=await self.preview()
        self.assertEqual(len(p["rows"]),len(TEMPLATE))
        self.assertEqual(p["rows"][0]["id"],str(EXISTING))
        await self.apply(p["token"])
        await self.wait()
        p2=await self.preview()
        self.assertEqual(p2["job_status"],"complete")
        self.assertIsNone(p2["token"])
        self.assertEqual(len(self.guild.calls),len(TEMPLATE)-1)
        self.assertEqual(len(self.store.configured_roles(PILOT_GUILD)),len(RULES))
        self.assertEqual(self.store.configured_roles(PILOT_GUILD)["SUP"],EXISTING)
        self.assertTrue(all(r["state"]=="preserved" for r in p2["rows"]))
        await self.apply(p["token"],status=409)
        self.assertEqual(len(self.guild.calls),len(TEMPLATE)-1)
        self.assertEqual(len(self.guild.channels),4)
        cat=self.guild.channels[0]
        self.assertTrue(all(x.category_id==cat.id for x in self.guild.channels[1:]))

    async def test_admin_creates_roles_but_owner_only_binds(self):
        p=await self.preview(ADMIN)
        self.assertFalse(p['owner'])
        self.assertTrue(all(r['reason']!='create_and_bind' for r in p['rows']))
        await self.apply(p['token'],ADMIN)
        await self.wait()
        self.assertEqual(self.store.configured_roles(PILOT_GUILD),{})
        p=await self.preview()
        self.assertEqual(sum(r['state']=='bind' for r in p['rows']),len(RULES))
        await self.apply(p['token'])
        await self.wait()
        self.assertEqual(len(self.guild.calls),len(TEMPLATE))
        self.assertEqual(len(self.store.configured_roles(PILOT_GUILD)),len(RULES))

    async def test_plan_actor_bound_changed_and_admin_revocation(self):
        p=await self.preview()
        await self.apply(p['token'],ADMIN,status=409)
        self.guild.roles.append(Role(self.guild,200000000000000099,TEMPLATE[0][2]))
        await self.apply(p['token'],status=409)
        self.assertEqual(self.guild.calls,[])
        p=await self.preview()
        self.assertEqual(p['rows'][0]['reason'],'name_collision')
        self.guild.members[OWNER].guild_permissions=discord.Permissions.none()
        await self.apply(p['token'],status=403)

    async def test_missing_forged_expired_token_and_concurrent_replay(self):
        self.assertEqual((await self.post('apply')).status,400)
        await self.apply('forged',status=409)
        with patch('bot.services.onboarding.time.time',return_value=1000000000):
            p=await self.preview()
        await self.apply(p['token'],status=409)
        self.assertEqual(self.guild.calls,[])
        p=await self.preview()
        outcomes=await asyncio.gather(self.post('apply',extra={'token':p['token']}),self.post('apply',extra={'token':p['token']}))
        self.assertEqual(sorted(r.status for r in outcomes),[202,409])
        await self.wait()
        self.assertEqual(len(self.guild.calls),len(TEMPLATE))

    async def test_name_collision_not_adopted_and_category_block(self):
        role=Role(self.guild,200000000000000998,TEMPLATE[0][2])
        self.guild.roles.append(role)
        category=Channel(self.guild,200000000000000997,TEMPLATE[-4][2],discord.ChannelType.category)
        self.guild.channels.append(category)
        p=await self.preview()
        self.assertEqual(p['rows'][0]['state'],'blocked')
        self.assertTrue(all(r['state']=='blocked' for r in p['rows'][-4:]))
        await self.apply(p['token']);await self.wait()
        self.assertNotIn('SUP',self.store.configured_roles(PILOT_GUILD))
        self.assertEqual(len(self.guild.channels),1)
        self.assertTrue(all(r[1]!=role.name for r in self.guild.calls))

    async def test_unknown_discord_mutation_is_fenced_across_restart(self):
        self.guild.fail_on=TEMPLATE[0][2]
        p=await self.preview()
        await self.apply(p['token']);await self.wait()
        self.assertEqual(self.journal.rows()[TEMPLATE[0][0]]['status'],'pending')
        self.assertEqual(len(self.guild.calls),1)
        self.assertEqual(self.journal.last()['result'],'uncertain')
        self.journal.recover()
        p2=await self.preview()
        self.assertEqual(p2['rows'][0]['reason'],'uncertain')
        self.guild.fail_on=None
        await self.apply(p2['token']);await self.wait()
        self.assertEqual(sum(c[1]==TEMPLATE[0][2] for c in self.guild.calls),1)
        self.assertNotIn('SUP',self.store.configured_roles(PILOT_GUILD))

    async def test_midrun_permission_revocation_stops_remaining(self):
        self.guild.hook=lambda guild,_,name:setattr(guild.members[OWNER],'guild_permissions',discord.Permissions.none())
        p=await self.preview()
        await self.apply(p['token']);await self.wait()
        self.assertEqual(len(self.guild.calls),1)
        self.assertEqual(self.store.configured_roles(PILOT_GUILD),{})
        self.assertEqual(self.journal.last()['result'],'authorization_changed')

    async def test_bot_permissions_blocks_without_create(self):
        self.guild.members[BOT].guild_permissions=discord.Permissions.none()
        p=await self.preview()
        self.assertTrue(all(r['state']=='blocked' for r in p['rows']))
        self.assertIsNone(p['token'])
        self.assertEqual(self.guild.calls,[])

    async def test_existing_category_drift_blocks_new_child_and_never_fixes(self):
        p=await self.preview()
        self.guild.fail_on=TEMPLATE[-3][2]
        await self.apply(p['token']);await self.wait()
        cat=self.guild.channels[0]
        cat.overwrites={}
        p2=await self.preview()
        self.assertEqual(p2['rows'][-4]['reason'],'changed_or_missing')
        self.assertEqual(p2['rows'][-2]['reason'],'category_blocked')
        self.assertEqual(cat.overwrites,{})

    async def test_no_concurrent_mapping_overwrite(self):
        self.guild.hook=lambda guild,kind,name:self.store.set_role(PILOT_GUILD,'SUP',EXISTING,actor=OWNER) if name==TEMPLATE[0][2] else None
        p=await self.preview()
        await self.apply(p['token']);await self.wait()
        self.assertEqual(self.store.configured_roles(PILOT_GUILD),{'SUP':EXISTING})
        self.assertEqual(self.journal.last()['result'],'plan_changed')

if __name__=='__main__':unittest.main()
