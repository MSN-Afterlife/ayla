import asyncio
from functools import wraps
from types import SimpleNamespace as NS

import pytest
from aiohttp.test_utils import TestClient, TestServer

from bot.config import Settings
from bot.services.miniplayer_api import MiniplayerApi, PILOT_GUILD, PREFIX, build_miniplayer_api
from bot.services.music_player import GuildMusicPlayer, Track

def run_async(fn):
    # The repository CI installs pytest, not pytest-asyncio.
    @wraps(fn)
    def wrapped(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return wrapped


KEY = "A" * 43
ACTOR = 111111111111111111
BOT = 222222222222222222
CHANNEL = 333333333333333333


class FakeVoice:
    def __init__(self,guild,channel):
        self.guild,self.channel=guild,channel
        self.connected=True
        self.playing=True
        self.paused=False
        self.stops=0
    def is_connected(self): return self.connected
    def is_playing(self): return self.playing
    def is_paused(self): return self.paused
    def pause(self): self.playing,self.paused=False,True
    def resume(self): self.playing,self.paused=True,False
    def stop(self): self.stops+=1;self.playing=self.paused=False


class Fixture:
    def __init__(self):
        self.guild=NS(id=PILOT_GUILD,unavailable=False)
        self.channel=NS(id=CHANNEL,guild=self.guild,permissions_for=lambda a:NS(view_channel=a.allowed,connect=a.allowed))
        self.actor=NS(id=ACTOR,bot=False,guild=self.guild,voice=NS(channel=self.channel),allowed=True)
        self.guild.me=NS(id=BOT,voice=NS(channel=self.channel))
        self.guild.get_member=lambda i:self.actor if i==ACTOR else None
        self.fresh=self.actor
        self.fetch_count=0
        async def fetch_member(i):
            assert i==ACTOR
            self.fetch_count+=1
            return self.fresh
        self.guild.fetch_member=fetch_member
        self.voice=FakeVoice(self.guild,self.channel)
        self.guild.voice_client=self.voice
        self.ready=True
        self.bot=NS(is_ready=lambda:self.ready,is_closed=lambda:False,user=NS(id=BOT),get_guild=lambda i:self.guild if i==PILOT_GUILD else None)
        self.player=GuildMusicPlayer(self.bot,PILOT_GUILD)
        self.player._current=Track("Título sintético", "https://example.invalid/private", "do-not-leak", "Fixture only",duration=180,artist="Artista sintético")
        self.player._voice_client=self.voice
        self.lock=asyncio.Lock()
        self.bot._music_service=NS(existing_player_for=lambda i:self.player if i==PILOT_GUILD else None,voice_lock_for=lambda i:self.lock)
        self.api=MiniplayerApi(self.bot,KEY)

    async def call(self,client,op="status",**kw):
        params={"guild_id":str(PILOT_GUILD),"actor_id":str(ACTOR),**kw}
        return await client.post(PREFIX+"/"+op,json=params,headers={"Authorization":"Bearer "+KEY})
    async def revision(self,client):
        r=await self.call(client);assert r.status==200
        return (await r.json())["revision"]
    async def action(self,client,rev,action,volume=None,**extra):
        # Advance only the API's synthetic cooldown; no live clocks/player/audio.
        self.api._last_control=-100
        return await self.call(client,"control",revision=rev,action=action,volume=volume,**extra)


def test_feature_is_staging_only_default_off_requires_dedicated_credentials():
    bot=NS()
    assert build_miniplayer_api(Settings(discord_token="x"),bot) is None
    assert build_miniplayer_api(Settings(discord_token="x",environment="production",miniplayer_api_enabled=True),bot) is None
    cfg=dict(discord_token="x",environment="staging",miniplayer_api_enabled=True,miniplayer_api_key=KEY,miniplayer_guild_id=PILOT_GUILD,staff_api_enabled=True,staff_api_key="B"*43,staff_api_port=8093)
    assert isinstance(build_miniplayer_api(Settings(**cfg),bot),MiniplayerApi)
    assert build_miniplayer_api(Settings(**(cfg|{"staff_api_enabled":False})),bot) is None
    for bad in [dict(miniplayer_guild_id=ACTOR),dict(staff_api_key=KEY),dict(miniplayer_api_key="short")]:
        with pytest.raises(ValueError):
            build_miniplayer_api(Settings(**(cfg|bad)),bot)


@run_async
async def test_status_has_only_non_media_metadata_and_read_never_fetches_discord():
    f=Fixture()
    async with TestClient(TestServer(f.api.create_app())) as c:
        resp=await f.call(c);data=await resp.json()
        assert resp.status==200 and data["active"] and data["title"]=="Título sintético"
        assert data["guild_id"]==str(PILOT_GUILD) and data["actor_id"]==str(ACTOR)
        assert set(data)=={"guild_id","actor_id","active","revision","state","title","artist","duration","position","volume"}
        assert "private" not in str(data) and "do-not-leak" not in str(data)
        assert f.fetch_count==0
        assert "no-store" in resp.headers["Cache-Control"]
        for mutate,restore in [
            (lambda:setattr(f,"ready",False),lambda:setattr(f,"ready",True)),
            (lambda:setattr(f.actor,"allowed",False),lambda:setattr(f.actor,"allowed",True)),
            (lambda:setattr(f.actor,"voice",None),lambda:setattr(f.actor,"voice",NS(channel=f.channel))),
            (lambda:setattr(f.voice,"connected",False),lambda:setattr(f.voice,"connected",True)),
            (lambda:setattr(f.actor,"guild",NS(id=ACTOR)),lambda:setattr(f.actor,"guild",f.guild)),
            (lambda:setattr(f.guild.me,"voice",None),lambda:setattr(f.guild.me,"voice",NS(channel=f.channel))),
            (lambda:setattr(f.actor.voice,"channel",NS(id=ACTOR,guild=f.guild)),lambda:setattr(f.actor.voice,"channel",f.channel)),
            (lambda:setattr(f.voice,"playing",False),lambda:setattr(f.voice,"playing",True)),
        ]:
            mutate()
            assert await (await f.call(c)).json()=={"guild_id":str(PILOT_GUILD),"actor_id":str(ACTOR),"active":False}
            restore()


@run_async
async def test_controls_current_track_only_with_fresh_membership_and_no_retry_after_skip():
    f=Fixture()
    async with TestClient(TestServer(f.api.create_app())) as c:
        rev=await f.revision(c)
        paused=await f.action(c,rev,"pause")
        assert paused.status==200 and (await paused.json())["state"]=="paused" and f.voice.paused
        repeated=await f.action(c,rev,"pause")
        assert repeated.status==409
        resumed=await f.action(c,rev,"resume")
        assert resumed.status==200 and (await resumed.json())["state"]=="playing"
        vol=await f.action(c,rev,"volume",75)
        assert vol.status==200 and (await vol.json())["volume"]==75
        f.fresh=NS(id=ACTOR,bot=False,guild=f.guild,voice=NS(channel=f.channel),allowed=False)
        denied=await f.action(c,rev,"skip")
        assert denied.status==403 and f.voice.stops==0
        f.fresh=f.actor
        f.player._play_generation+=1
        assert (await f.action(c,rev,"skip")).status==409 and f.voice.stops==0
        current=await f.revision(c)
        assert current!=rev
        ok=await f.action(c,current,"skip")
        assert ok.status==200 and not (await ok.json())["active"] and f.voice.stops==1
        # Simulate asynchronous provider reporting an old track as playing.
        f.voice.playing=True
        assert (await f.action(c,current,"skip")).status==403 and f.voice.stops==1
        f.player._play_generation+=1
        assert (await (await f.call(c)).json())["active"]
        assert f.fetch_count>=5


@run_async
async def test_parse_denies_forged_credentials_wrong_scope_ambiguous_and_invalid_values():
    f=Fixture()
    async with TestClient(TestServer(f.api.create_app())) as c:
        assert (await c.post(PREFIX+"/status",json={})).status==401
        assert (await f.call(c,guild_id=str(ACTOR))).status==403
        assert (await f.call(c,actor_id=ACTOR)).status==400
        assert (await f.call(c,other="extra")).status==400
        assert (await f.call(c,actor_id=str(CHANNEL))).status==200
        rev=await f.revision(c)
        for value in [True,-1,201,"50",0.5,None]:
            assert (await f.action(c,rev,"volume",value)).status==400
        assert (await f.action(c,rev,"play")).status==400
        assert (await f.action(c,rev,"pause",42)).status==400
        assert (await f.action(c,"wrong","skip")).status==400
        dup='{"guild_id":"'+str(PILOT_GUILD)+'","actor_id":"'+str(ACTOR)+'","actor_id":"'+str(CHANNEL)+'"}'
        r=await c.post(PREFIX+"/status",data=dup,headers={"Authorization":"Bearer "+KEY,"Content-Type":"application/json"})
        assert r.status==400 and f.voice.stops==0
        assert (await c.get(PREFIX+"/status")).status==405


@run_async
async def test_member_moves_during_control_wait_and_lavalink_volume_failure(monkeypatch):
    f=Fixture()
    async with TestClient(TestServer(f.api.create_app())) as c:
        rev=await f.revision(c)
        async def moved(i):
            f.actor.voice=None
            return f.actor
        f.guild.fetch_member=moved
        assert (await f.action(c,rev,"skip")).status==403 and f.voice.stops==0
    f=Fixture()
    from bot.services import music_player
    monkeypatch.setattr(music_player,"_is_lavalink_voice",lambda v:v is f.voice)
    async def volume_failure(value): raise RuntimeError("private provider failure")
    f.voice.set_volume=volume_failure
    with pytest.raises(RuntimeError):
        await f.player.set_volume_confirmed(100,f.voice)
    assert f.player.volume_percent==60
    async def volume_ok(value): assert value==105
    f.voice.set_volume=volume_ok
    assert await f.player.set_volume_confirmed(105,f.voice)==105 and f.player.volume_percent==105


@run_async
async def test_shared_listener_routes_still_require_separate_bearer(tmp_path):
    from bot.services.staff_dashboard_api import StaffApi
    from bot.services.staff_points import StaffStore
    f=Fixture()
    staff_key="S"*43
    staff=StaffApi(environment="staging", key=staff_key, port=8093, store=StaffStore(str(tmp_path/"staff.sqlite")),
        is_ready=f.bot.is_ready,get_guild=f.bot.get_guild,fetch_guild=lambda i:None,miniplayer_api=f.api)
    async with TestClient(TestServer(staff.create_app())) as c:
        body={"guild_id":str(PILOT_GUILD),"actor_id":str(ACTOR)}
        rejected=await c.post(PREFIX+"/status",json=body,headers={"Authorization":"Bearer "+staff_key})
        assert rejected.status==401
        assert (await f.call(c)).status==200
        rejected=await c.post("/internal/v1/staff/overview",json=body,headers={"Authorization":"Bearer "+KEY})
        assert rejected.status==401
