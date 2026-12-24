"""Staging-only setup of a small, non-destructive Discord template.

Existing objects are never adopted by name, edited, moved, assigned or deleted.
Each Discord creation is preceded by a durable pending record. If the outcome
is uncertain, the record blocks automatic retries rather than risking duplicates.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import sqlite3
import time

import discord
from aiohttp import web

from bot.services.staff_points import PILOT_GUILD, RULES
from bot.services.staff_dashboard_api import KEY, ROLE_LABELS, _snowflake, _unique_fields, _bad_constant

PREFIX = "/internal/v1/onboarding"
TTL = 180
PLAN_VERSION = 1
TOKEN = re.compile(r"[0-9]{10}\.[0-9a-f]{64}\.[0-9a-f]{32}\.[0-9a-f]{64}")
HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
CATEGORY = "category"
TYPES = {"category": discord.ChannelType.category, "text": discord.ChannelType.text, "voice": discord.ChannelType.voice}
TEMPLATE = (
    *((f"staff:{code}", "role", f"Ayla · {ROLE_LABELS[code]} ({code})") for code in RULES),
    (CATEGORY, "category", "Ayla · Administração"),
    ("config", "text", "ayla-config"),
    ("logs", "text", "ayla-logs"),
    ("voice", "voice", "ayla-staff"),
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS provisioned (
 guild INTEGER NOT NULL, item TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('pending','created')),
 discord_id INTEGER, actor INTEGER NOT NULL, job TEXT NOT NULL, updated TEXT NOT NULL,
 PRIMARY KEY(guild,item), UNIQUE(guild,discord_id)
);
CREATE TABLE IF NOT EXISTS job (
 guild INTEGER NOT NULL, id TEXT NOT NULL, actor INTEGER NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('running','complete','partial')),
 created INTEGER NOT NULL, finished INTEGER, result TEXT, plan_hash TEXT NOT NULL, PRIMARY KEY(guild,id), UNIQUE(guild,plan_hash)
);
CREATE UNIQUE INDEX IF NOT EXISTS job_running ON job(guild) WHERE status='running';
"""
class Denied(Exception):
    pass
class Unavailable(Exception):
    pass
class Stale(Exception):
    pass

def respond(data, status=200):
    return web.json_response(data, status=status, headers=HEADERS)

def now_iso():
    return datetime.now(timezone.utc).isoformat()

class Journal:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def db(self, write=False):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=2)
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript(SCHEMA)
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def rows(self):
        with self.db() as conn:
            return {r["item"]:dict(r) for r in conn.execute("SELECT * FROM provisioned WHERE guild=?", (PILOT_GUILD,))}

    def last(self):
        with self.db() as conn:
            row = conn.execute("SELECT id,status,result,created,finished FROM job WHERE guild=? ORDER BY rowid DESC LIMIT 1", (PILOT_GUILD,)).fetchone()
            return dict(row) if row else None

    def recover(self):
        # One listener per pilot. A process restart never resumes unconfirmed work.
        with self.db(True) as conn:
            conn.execute("UPDATE job SET status='partial',result='interrupted',finished=? WHERE guild=? AND status='running'",
                         (int(time.time()), PILOT_GUILD))

    def claim(self, actor, token):
        job = secrets.token_hex(16)
        try:
            with self.db(True) as conn:
                conn.execute("INSERT INTO job VALUES (?,?,?,?,?,?,?,?)",
                             (PILOT_GUILD,job,actor,"running",int(time.time()),None,None,hashlib.sha256(token.encode()).hexdigest()))
        except sqlite3.IntegrityError:
            raise Stale from None
        return job

    def reserve(self, item, actor, job):
        try:
            with self.db(True) as conn:
                conn.execute("INSERT INTO provisioned VALUES (?,?,?,?,?,?,?)",
                             (PILOT_GUILD,item,"pending",None,actor,job,now_iso()))
        except sqlite3.IntegrityError:
            raise Stale from None

    def record(self, item, object_id, job):
        with self.db(True) as conn:
            n = conn.execute("UPDATE provisioned SET status='created',discord_id=?,updated=? WHERE guild=? AND item=? AND job=? AND status='pending'",
                             (object_id,now_iso(),PILOT_GUILD,item,job)).rowcount
            if n != 1:
                raise Stale

    def finish(self, job, status, result):
        with self.db(True) as conn:
            conn.execute("UPDATE job SET status=?,result=?,finished=? WHERE guild=? AND id=? AND status='running'",
                         (status,result,int(time.time()),PILOT_GUILD,job))

@dataclass
class Snapshot:
    guild: object
    actor: object
    bot: object
    channels: list
    roles: dict
    owner: bool

def safe_id(value):
    if type(value) is not int or value <= 0:
        raise Unavailable
    _snowflake(str(value))
    return value

def own(obj):
    return getattr(getattr(obj,"guild",None),"id",None) == PILOT_GUILD

def permissions_overwrites(guild, bot, kind):
    grant = {"view_channel": True, "read_message_history": True}
    if kind == "text":
        grant["send_messages"] = True
    if kind == "voice":
        grant["connect"] = True
    return {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        bot: discord.PermissionOverwrite(**grant),
    }

def overwrites_match(channel, guild, bot, kind):
    # Use target IDs, not names or cached permission decisions.
    def normalize(mapping):
        return {target.id: tuple(v.value for v in overwrite.pair()) for target,overwrite in mapping.items()}
    return normalize(channel.overwrites) == normalize(permissions_overwrites(guild,bot,kind))

class Onboarding:
    def __init__(self, *, bot, key, store, journal):
        if not isinstance(key,str) or KEY.fullmatch(key) is None:
            raise ValueError("Use uma credencial exclusiva para onboarding.")
        self.bot, self.key, self.store, self.journal = bot,key,store,journal
        self._lock = asyncio.Lock()
        self._task = None

    def mount(self, app):
        self.journal.recover()
        app.router.add_post(PREFIX+"/preview", self.preview_handler)
        app.router.add_post(PREFIX+"/apply", self.apply_handler)
        app.on_cleanup.append(self.cleanup)

    async def cleanup(self, _app):
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task,return_exceptions=True)

    async def identity(self, actor_id):
        if not self.bot.is_ready():
            raise Unavailable
        cached = self.bot.get_guild(PILOT_GUILD)
        if cached is None or cached.id != PILOT_GUILD:
            raise Denied
        if cached.unavailable:
            raise Unavailable
        try:
            async with asyncio.timeout(7):
                guild = await self.bot.fetch_guild(PILOT_GUILD)
                if guild.id != PILOT_GUILD or guild.unavailable:
                    raise Unavailable
                member = await guild.fetch_member(actor_id)
                if member.id != actor_id or not own(member) or member.bot or not member.guild_permissions.administrator:
                    raise Denied
                bot_id = getattr(getattr(self.bot,"user",None),"id",None)
                if bot_id is None:
                    raise Unavailable
                bot = await guild.fetch_member(bot_id)
                if bot.id != bot_id or not own(bot) or not bot.bot:
                    raise Unavailable
                channels = await guild.fetch_channels()
                if any(not own(c) for c in channels) or any(not own(r) for r in guild.roles):
                    raise Unavailable
                if not self.bot.is_ready():
                    raise Unavailable
                return Snapshot(guild,member,bot,channels,{r.id:r for r in guild.roles},guild.owner_id==actor_id)
        except (discord.Forbidden,discord.NotFound) as exc:
            raise Denied from exc
        except (discord.DiscordException,TimeoutError,OSError) as exc:
            raise Unavailable from exc

    def plan(self, snap):
        registered = self.journal.rows()
        mapping = self.store.configured_roles(PILOT_GUILD)
        channels_by_id = {c.id:c for c in snap.channels}
        category_record = registered.get(CATEGORY)
        category_id = category_record["discord_id"] if category_record and category_record["status"]=="created" else None
        perms = snap.bot.guild_permissions
        may_roles = perms.manage_roles and snap.bot.top_role.position > 0
        may_channels = (perms.manage_channels and perms.manage_roles and perms.view_channel
                        and perms.read_message_history and perms.send_messages and perms.connect
                        and snap.guild.default_role is not None)
        rows = []
        for item, kind, name in TEMPLATE:
            record = registered.get(item)
            code = item.split(":")[1] if kind=="role" else None
            mapped = mapping.get(code) if code else None
            def row(state,reason,object_id=None):
                return {"key":item,"kind":kind,"name":name,"state":state,"reason":reason,
                        "id":str(object_id) if object_id is not None else None}
            if record and record["status"]=="pending":
                rows.append(row("blocked","uncertain")); continue
            if mapped:
                found = snap.roles.get(mapped)
                if found and not found.is_default() and not found.managed:
                    rows.append(row("preserved","staff_mapping",mapped))
                else:
                    rows.append(row("blocked","missing_mapping",mapped))
                continue
            if record:
                oid = record["discord_id"]
                obj = snap.roles.get(oid) if kind=="role" else channels_by_id.get(oid)
                if kind=="role":
                    valid = obj is not None and own(obj) and not obj.managed and not obj.is_default() and obj.permissions.value==0
                else:
                    valid = (obj is not None and own(obj) and obj.type==TYPES[kind]
                             and (kind=="category" or obj.category_id==category_id)
                             and overwrites_match(obj,snap.guild,snap.bot,kind))
                if valid:
                    # Can bind an already provisioned empty role later when owner explicitly confirms.
                    if kind=="role" and snap.owner:
                        rows.append(row("bind","bind_role",oid))
                    else:
                        rows.append(row("preserved","provisioned",oid))
                else:
                    rows.append(row("blocked","changed_or_missing",oid))
                continue
            if kind=="role":
                collision = any(r.name.casefold()==name.casefold() for r in snap.roles.values())
                ok = may_roles and len(snap.roles)<250
            else:
                collision = any(c.name.casefold()==name.casefold() for c in snap.channels)
                ok = may_channels and len(snap.channels)<500
            if collision:
                rows.append(row("blocked","name_collision")); continue
            if not ok:
                rows.append(row("blocked","bot_permissions_or_limit")); continue
            if kind in ("text","voice"):
                parent=next(r for r in rows if r["key"]==CATEGORY)
                if parent["state"] not in ("create","preserved"):
                    rows.append(row("blocked","category_blocked")); continue
            rows.append(row("create","create_and_bind" if kind=="role" and snap.owner else "create"))
        # No partially authorized batch because of role/channel limits.
        if len(snap.roles)+sum(r["state"]=="create" and r["kind"]=="role" for r in rows)>250:
            for r in rows:
                if r["state"]=="create" and r["kind"]=="role":
                    r.update(state="blocked",reason="bot_permissions_or_limit")
        if len(snap.channels)+sum(r["state"]=="create" and r["kind"]!="role" for r in rows)>500:
            for r in rows:
                if r["state"]=="create" and r["kind"]!="role":
                    r.update(state="blocked",reason="bot_permissions_or_limit")
        return rows

    def digest(self, actor, rows):
        return hashlib.sha256(json.dumps([PLAN_VERSION,PILOT_GUILD,actor,rows],sort_keys=True,separators=(",",":")).encode()).hexdigest()

    def token(self, actor, rows):
        payload=f"{int(time.time())+TTL}.{self.digest(actor,rows)}.{secrets.token_hex(16)}"
        return payload+"."+hmac.new(self.key.encode(), payload.encode(), hashlib.sha256).hexdigest()

    def match_token(self, actor, rows, token):
        if not isinstance(token,str) or TOKEN.fullmatch(token) is None:
            return False
        expiry,digest,nonce,sig=token.split(".")
        expected=hmac.new(self.key.encode(),f"{expiry}.{digest}.{nonce}".encode(),hashlib.sha256).hexdigest()
        return (int(time.time())<=int(expiry)<=int(time.time())+TTL
                and hmac.compare_digest(sig,expected) and hmac.compare_digest(digest,self.digest(actor,rows)))

    def bind(self, code, role, actor):
        # Do not overwrite concurrently added mappings, even before their first event.
        with self.store.connection(True) as db:
            existing=db.execute("SELECT role FROM staff_role WHERE guild=? AND code=?", (PILOT_GUILD,code)).fetchone()
            if existing:
                if existing["role"]!=role:
                    raise Stale
                return
            db.execute("INSERT INTO staff_role VALUES (?,?,?)",(PILOT_GUILD,code,role))
            self.store._audit_config(db,PILOT_GUILD,actor,"role",code,None,str(role))

    async def run(self, job, actor_id, rows):
        status,result="partial","interrupted"
        try:
            for approved in rows:
                if approved["state"] not in ("create","bind"):
                    continue
                snap=await self.identity(actor_id)
                current=next(r for r in self.plan(snap) if r["key"]==approved["key"])
                # State may transition only because this run created an exact category.
                if current!=approved:
                    raise Stale
                item,kind,name=approved["key"],approved["kind"],approved["name"]
                code=item.split(":")[1] if kind=="role" else None
                if approved["state"]=="bind":
                    if not snap.owner:
                        raise Denied
                    self.bind(code,int(approved["id"]),actor_id)
                    continue
                self.journal.reserve(item,actor_id,job)
                reason=f"Ayla onboarding staging {job[:8]} / {actor_id}"
                async with asyncio.timeout(30):
                    if kind=="role":
                        obj=await snap.guild.create_role(name=name,permissions=discord.Permissions.none(),
                                                         hoist=False,mentionable=False,reason=reason)
                    elif kind=="category":
                        obj=await snap.guild.create_category(name,overwrites=permissions_overwrites(snap.guild,snap.bot,kind),reason=reason)
                    else:
                        parent=self.journal.rows().get(CATEGORY)
                        cat=next((c for c in snap.channels if parent and c.id==parent["discord_id"]),None)
                        if cat is None or cat.type!=TYPES["category"] or not overwrites_match(cat,snap.guild,snap.bot,"category"):
                            raise Stale
                        create=snap.guild.create_text_channel if kind=="text" else snap.guild.create_voice_channel
                        obj=await create(name,category=cat,overwrites=permissions_overwrites(snap.guild,snap.bot,kind),reason=reason)
                if not own(obj) or obj.name!=name:
                    raise Unavailable
                oid=safe_id(obj.id)
                if kind=="role":
                    if obj.managed or obj.is_default() or obj.permissions.value!=0:
                        raise Unavailable
                elif obj.type!=TYPES[kind] or not overwrites_match(obj,snap.guild,snap.bot,kind):
                    raise Unavailable
                self.journal.record(item,oid,job)
                if approved["reason"]=="create_and_bind":
                    # Repeat current actor check after creation; do not give an ex-owner a config write.
                    fresh=await self.identity(actor_id)
                    if not fresh.owner:
                        raise Denied
                    actual=fresh.roles.get(oid)
                    if actual is None or actual.permissions.value!=0 or actual.managed or actual.is_default():
                        raise Stale
                    self.bind(code,oid,actor_id)
            status,result="complete","finished"
        except Denied:
            result="authorization_changed"
        except Stale:
            result="plan_changed"
        except Exception:
            # Discord can fail after accepting a mutation. Leave pending claims
            # fenced instead of trying to infer whether the remote write happened.
            result="uncertain"
        finally:
            self.journal.finish(job,status,result)

    async def request(self, req, apply):
        auth=req.headers.getall("Authorization",[])
        if len(auth)!=1:
            return respond({"error":"unauthorized"},401)
        scheme,_,credential=auth[0].partition(" ")
        if scheme.lower()!="bearer" or KEY.fullmatch(credential) is None or not hmac.compare_digest(credential,self.key):
            return respond({"error":"unauthorized"},401)
        if req.content_type!="application/json":
            return respond({"error":"invalid_request"},400)
        try:
            body=await req.json(loads=lambda raw:json.loads(raw,object_pairs_hook=_unique_fields,parse_constant=_bad_constant))
            if not isinstance(body,dict) or set(body)!={"guild_id","actor_id"}|({"token"} if apply else set()):
                raise ValueError
            guild,actor=_snowflake(body["guild_id"]),_snowflake(body["actor_id"])
        except (ValueError,TypeError,LookupError,UnicodeError,RecursionError):
            return respond({"error":"invalid_request"},400)
        if guild!=PILOT_GUILD:
            return respond({"error":"forbidden"},403)
        # Bound Discord requests from one pilot; apply is fenced by the database as well.
        try:
            async with asyncio.timeout(1):
                await self._lock.acquire()
        except TimeoutError:
            return respond({"error":"unavailable"},503)
        try:
            snap=await self.identity(actor)
            rows=self.plan(snap)
            job=self.journal.last()
            busy=bool(job and job["status"]=="running")
            has_actions=any(r["state"] in ("create","bind") for r in rows)
            if apply:
                if busy or not has_actions or not self.match_token(actor,rows,body["token"]):
                    return respond({"error":"conflict"},409)
                job_id=self.journal.claim(actor,body["token"])
                self._task=asyncio.create_task(self.run(job_id,actor,rows))
                return respond({"guild_id":str(guild),"actor_id":str(actor),"status":"running"},202)
            return respond({"guild_id":str(guild),"actor_id":str(actor),
                            "rows":rows,"owner":snap.owner,
                            "token":self.token(actor,rows) if has_actions and not busy else None,
                            "job_status":job["status"] if job else None,
                            "job_result":job["result"] if job else None})
        except Denied:
            return respond({"error":"forbidden"},403)
        except Stale:
            return respond({"error":"conflict"},409)
        except (Unavailable,discord.HTTPException,TimeoutError,OSError,sqlite3.Error,ValueError):
            return respond({"error":"unavailable"},503)
        finally:
            self._lock.release()

    async def preview_handler(self, req):
        return await self.request(req,False)

    async def apply_handler(self, req):
        return await self.request(req,True)


def build_onboarding(settings, bot, store):
    if settings.environment!="staging" or not settings.staff_api_enabled or not settings.onboarding_api_enabled:
        return None
    key=settings.onboarding_api_key
    if key in {settings.staff_api_key,settings.discord_token,settings.site_api_key,settings.site_admin_api_key,
               settings.christmas_site_api_key,settings.christmas_admin_api_key,settings.ayla_minecraft_internal_token,
               settings.migration_engine_token,getattr(settings,"dashboard_read_api_key",None),
               getattr(settings,"music_api_key",None),getattr(settings,"music_dashboard_api_key",None),getattr(settings,"miniplayer_api_key",None)}:
        raise ValueError("Use uma credencial exclusiva para onboarding.")
    return Onboarding(bot=bot,key=key,store=store,journal=Journal(store.path.with_name("onboarding.sqlite3")))
