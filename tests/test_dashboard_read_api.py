import unittest
from types import SimpleNamespace

import discord
from aiohttp.test_utils import TestClient, TestServer

from bot.services.dashboard_read_api import DashboardReadApi, PREFIX

GUILD_A, GUILD_B = 100000000000000001, 100000000000000002
GUILD_C = 100000000000000003
ACTOR = 123456789012345678
KEY = "dashboard-only-test-secret_" * 2


class FakeGuild:
    def __init__(self, guild_id, *, owner_id=None):
        self.id = guild_id
        self.owner_id = owner_id
        self.unavailable = False
        self.admin = False
        self.is_member = True
        self.member_guild = self
        self.returned_member_id = ACTOR

    async def fetch_member(self, _requested):
        if not self.is_member:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not found"), "missing")
        return SimpleNamespace(
            id=self.returned_member_id, guild=self.member_guild,
            guild_permissions=discord.Permissions(administrator=self.admin),
        )


class DashboardReadApiTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ready = True
        self.guild_a = FakeGuild(GUILD_A)
        self.guild_b = FakeGuild(GUILD_B)
        self.cached = {GUILD_A: self.guild_a, GUILD_B: self.guild_b}
        self.fresh = {GUILD_A: self.guild_a, GUILD_B: self.guild_b}
        self.fetched = []
        self.fetch_exception = None

        async def fetch(guild_id):
            self.fetched.append(guild_id)
            if self.fetch_exception:
                raise self.fetch_exception
            return self.fresh[guild_id]

        api = DashboardReadApi(
            key=KEY, port=8092, is_ready=lambda: self.ready, get_guild=self.cached.get, fetch_guild=fetch,
        )
        self.client = TestClient(TestServer(api.create_app()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def post(self, route, data, key=KEY):
        headers = {} if key is None else {"Authorization": "Bearer " + key}
        return await self.client.post(PREFIX + "/" + route, headers=headers, json=data)

    async def authorize(self, guild=GUILD_A, actor=ACTOR, key=KEY):
        return await self.post("authorize", {"guild_id": str(guild), "actor_id": str(actor)}, key)

    async def test_credential_is_exclusive_and_no_cors(self):
        for key in (None, "site-admin-token_" * 4, "a"*43):
            response = await self.authorize(key=key)
            self.assertEqual(response.status, 401)
            self.assertEqual(await response.json(), {"error":"unauthorized"})
            self.assertNotIn("Access-Control-Allow-Origin",response.headers)
        self.assertEqual(self.fetched, [])
        self.assertEqual((await self.client.get(PREFIX+"/authorize")).status,405)

    async def test_installation_returns_only_requested_exact_available_ids(self):
        self.guild_b.unavailable = True
        response = await self.post("installed", {"guild_ids":[str(GUILD_A),str(GUILD_B),str(GUILD_C)]})
        self.assertEqual(response.status,200)
        self.assertEqual(await response.json(),{"installed_guild_ids":[str(GUILD_A)]})
        self.assertEqual(response.headers.get("Cache-Control"),"private, no-store")
        self.cached[GUILD_C] = self.guild_a
        result = await self.post("installed", {"guild_ids":[str(GUILD_C)]})
        self.assertEqual(await result.json(),{"installed_guild_ids":[]})

    async def test_targets_and_body_shape_fail_closed(self):
        for value in [GUILD_A,"0"+str(GUILD_A),"18446744073709551616","guild",None]:
            response = await self.post("authorize", {"guild_id":value,"actor_id":str(ACTOR)})
            self.assertEqual(response.status,400)
        response = await self.post("installed", {"guild_ids":[str(GUILD_A),str(GUILD_A)]})
        self.assertEqual(response.status,400)
        response = await self.post("installed", {"guild_ids":[str(GUILD_A)], "limit":999})
        self.assertEqual(response.status,400)
        response = await self.client.post(PREFIX+"/authorize", headers={"Authorization":"Bearer "+KEY,"Content-Type":"application/json"}, data='{"guild_id":"'+str(GUILD_A)+'","guild_id":"'+str(GUILD_B)+'","actor_id":"'+str(ACTOR)+'"}')
        self.assertEqual(response.status,400)
        self.assertEqual(self.fetched,[])

    async def test_guild_authorization_uses_exact_current_membership(self):
        self.guild_a.admin = True
        self.guild_b.admin = False
        self.assertEqual(await (await self.authorize()).json(),{"authorized":True})
        self.assertEqual(await (await self.authorize(GUILD_B)).json(),{"authorized":False})
        self.guild_a.admin = False
        self.assertEqual(await (await self.authorize()).json(),{"authorized":False})
        self.guild_b.owner_id = ACTOR
        self.assertEqual(await (await self.authorize(GUILD_B)).json(),{"authorized":True})
        self.guild_b.is_member = False
        self.assertEqual(await (await self.authorize(GUILD_B)).json(),{"authorized":False})
        self.assertEqual(self.fetched,[GUILD_A,GUILD_B,GUILD_A,GUILD_B,GUILD_B])

    async def test_mismatched_member_and_guild_fail_closed(self):
        self.guild_a.admin = True
        self.guild_a.member_guild = self.guild_b
        self.assertEqual(await (await self.authorize()).json(),{"authorized":False})
        self.guild_a.member_guild = self.guild_a
        self.guild_a.returned_member_id = 223456789012345678
        self.assertEqual(await (await self.authorize()).json(),{"authorized":False})
        self.fresh[GUILD_A] = self.guild_b
        self.assertEqual((await self.authorize()).status,503)
        self.assertEqual(await (await self.authorize(GUILD_C)).json(),{"authorized":False})

    async def test_gateway_or_rest_failure_is_indeterminate(self):
        self.ready = False
        self.assertEqual((await self.authorize()).status,503)
        self.assertEqual((await self.post("installed", {"guild_ids":[]})).status,503)
        self.ready = True
        self.fetch_exception = discord.HTTPException(SimpleNamespace(status=500,reason="Failure"),"unavailable")
        self.assertEqual((await self.authorize()).status,503)
