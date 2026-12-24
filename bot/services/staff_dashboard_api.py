"""Private, staging-only bridge into the canonical StaffStore ledger.

The trusted dashboard Worker authenticates the browser and supplies actor_id.
Every call repeats current Discord membership and exact-guild authorization;
no browser token, cached administrator bit, or global economy API is accepted.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import re
import sqlite3
from dataclasses import dataclass

import discord
from aiohttp import web

from bot.services.staff_points import (
    BRT, LEVELS, PILOT_GUILD, RULES, StaffConflict, StaffError, StaffForbidden,
    StaffNotFound, StaffStore, level_for, normalized_code, now, staff_store_path,
)

PREFIX = "/internal/v1/staff"
KEY = re.compile(r"[A-Za-z0-9_-]{43,128}")
SNOWFLAKE = re.compile(r"[1-9][0-9]{16,19}")
EVENT_ID = re.compile(r"[1-9][0-9]{0,18}")
SQLITE_MAX_INT = (1 << 63) - 1
PAGE_SIZE = 25
HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
ROLE_LABELS = {
    "SUP": "Suporte", "MOD": "Moderação", "OP": "Operador do Sistema",
    "COD": "Coordenação", "CHT": "Operador de Chat", "VCE": "Operador de Call",
    "EVT": "Eventos", "DEV": "Desenvolvimento", "PJT": "Projetos",
    "ART": "Ilustração", "SND": "Design sonoro", "MDG": "Minecraft Design",
    "UIX": "Design de interfaces", "MKT": "Marketing", "PTN": "Parcerias",
    "SYS": "Sysadmin", "TL": "Tech Leaders",
}
ROUTES = {
    "overview": set(),
    "register": {"code", "tier", "evidence", "detail"},
    "queue": {"cursor"},
    "history": {"scope", "cursor"},
    "event": {"event_id"},
    "review": {"event_id", "decision", "tier", "impact", "impact_verified", "reason"},
    "reverse": {"event_id", "reason"},
    "rank": {"code", "period"},
    "configure-role": {"code", "role_id"},
    "configure-reviewer": {"member_id", "enabled"},
}

EVENTS = """
SELECT e.id, e.member, e.code, e.detail, e.evidence, e.candidate, e.suggested,
       e.month, e.created_at, r.points, r.reason, r.reviewer, r.reviewed_at,
       x.reason AS reversal_reason,
       CASE WHEN x.kind IS NOT NULL THEN 'reversed' WHEN r.event IS NULL THEN 'pending'
            WHEN r.points=0 THEN 'rejected' ELSE 'approved' END AS status
FROM staff_event e LEFT JOIN staff_review r ON r.guild=e.guild AND r.event=e.id
LEFT JOIN staff_ledger x ON x.guild=e.guild AND x.event=e.id AND x.kind=-1
"""


def _json(value, status=200):
    return web.json_response(value, status=status, headers=HEADERS)


def _error(code, status, message=None):
    payload = {"error": code}
    if message:
        payload["message"] = message
    return _json(payload, status)


def _unique_fields(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate field")
        out[key] = value
    return out


def _bad_constant(_value):
    raise ValueError("non-finite JSON")


def _id(value, pattern):
    if not isinstance(value, str) or pattern.fullmatch(value) is None or int(value) > SQLITE_MAX_INT:
        raise StaffError("Identificador inválido.")
    return int(value)


def _snowflake(value):
    return _id(value, SNOWFLAKE)


def _event_id(value):
    return _id(value, EVENT_ID)


def _cursor(value):
    return None if value is None else _event_id(value)


def _text(value, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise StaffError("Campo de texto ausente ou inválido.")
    # Exporting a surrogate/NUL to SQLite would make malformed input a 500.
    if "\x00" in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise StaffError("Campo de texto inválido.")
    return value


def _choice(value, options):
    if not isinstance(value, str) or value not in options:
        raise StaffError("Opção inválida.")
    return value


def _tier(value):
    if type(value) is not int or value not in (1, 2, 3):
        raise StaffError("Faixa inválida.")
    return value


def _code(value):
    return normalized_code(_text(value, 3))


def _bool(value):
    if type(value) is not bool:
        raise StaffError("Campo lógico inválido.")
    return value


def _validate(route, body):
    args = {}
    if route == "register":
        args = dict(code=_code(body["code"]), tier=_tier(body["tier"]),
                    evidence=_text(body["evidence"], 240), detail=_text(body["detail"], 400))
    elif route == "queue":
        args = dict(cursor=_cursor(body["cursor"]))
    elif route == "history":
        args = dict(scope=_choice(body["scope"], ("self", "team")), cursor=_cursor(body["cursor"]))
    elif route == "event":
        args = dict(event_id=_event_id(body["event_id"]))
    elif route == "review":
        decision = _choice(body["decision"], ("approve", "reject"))
        verified = _bool(body["impact_verified"])
        if decision == "approve":
            tier = _tier(body["tier"])
            impact = body["impact"]
            if type(impact) is not int or impact not in (0, 5, 10):
                raise StaffError("Impacto inválido.")
            if verified != (impact > 0):
                raise StaffError("Confirme a verificação da evidência antes de atribuir impacto positivo.")
        else:
            if body["tier"] is not None or body["impact"] is not None or verified:
                raise StaffError("Rejeição não concede faixa ou impacto.")
            tier, impact = 1, 0
        args = dict(event_id=_event_id(body["event_id"]), reject=decision == "reject", tier=tier,
                    impact=impact, reason=_text(body["reason"], 300))
    elif route == "reverse":
        args = dict(event_id=_event_id(body["event_id"]), reason=_text(body["reason"], 300))
    elif route == "rank":
        args = dict(code=_code(body["code"]), period=_choice(body["period"], ("monthly", "all")))
    elif route == "configure-role":
        args = dict(code=_code(body["code"]), role_id=_snowflake(body["role_id"]))
    elif route == "configure-reviewer":
        args = dict(member_id=_snowflake(body["member_id"]), enabled=_bool(body["enabled"]))
    return args


@dataclass(frozen=True)
class Actor:
    id: int
    role_ids: frozenset[int]
    owner: bool


def _event(row):
    return {
        "id": str(row["id"]), "member_id": str(row["member"]), "code": row["code"],
        "detail": row["detail"], "evidence": row["evidence"], "candidate": row["candidate"],
        "suggested": row["suggested"], "month": row["month"], "created_at": row["created_at"],
        "status": row["status"], "points": row["points"], "reason": row["reason"],
        "reviewer_id": str(row["reviewer"]) if row["reviewer"] is not None else None,
        "reviewed_at": row["reviewed_at"], "reversal_reason": row["reversal_reason"],
    }


class StaffDashboard:
    """Read projections from StaffStore; mutations use its existing transactions."""

    def __init__(self, store: StaffStore):
        self.store = store

    @staticmethod
    def _rights(db, actor):
        mapping = {r["code"]: r["role"] for r in db.execute(
            "SELECT code,role FROM staff_role WHERE guild=?", (PILOT_GUILD,)
        ) if r["code"] in RULES}
        assigned = [code for code in RULES if mapping.get(code) in actor.role_ids]
        reviewer = db.execute("SELECT 1 FROM staff_reviewer WHERE guild=? AND member=?",
                              (PILOT_GUILD, actor.id)).fetchone() is not None
        if not assigned and not reviewer and not actor.owner:
            raise StaffForbidden("O módulo é restrito à staff configurada neste servidor.")
        return mapping, assigned, reviewer

    @staticmethod
    def _page(db, *, mode, actor, cursor):
        where = " e.guild=?"
        params = [PILOT_GUILD]
        if mode == "self":
            where += " AND e.member=?"
            params.append(actor.id)
        if mode == "queue":
            where += " AND r.event IS NULL"
        if cursor is not None:
            where += " AND e.id>?" if mode == "queue" else " AND e.id<?"
            params.append(cursor)
        order = "ASC" if mode == "queue" else "DESC"
        rows = db.execute(EVENTS + " WHERE" + where + " ORDER BY e.id " + order + " LIMIT ?",
                          (*params, PAGE_SIZE + 1)).fetchall()
        return {"events": [_event(row) for row in rows[:PAGE_SIZE]],
                "next_cursor": str(rows[PAGE_SIZE-1]["id"]) if len(rows) > PAGE_SIZE else None}

    @staticmethod
    def _progress(db, actor, assigned):
        xp_by_code = {r["code"]: r["xp"] for r in db.execute(
            "SELECT e.code,SUM(l.delta) AS xp FROM staff_event e JOIN staff_ledger l ON l.guild=e.guild AND l.event=e.id "
            "WHERE e.guild=? AND e.member=? GROUP BY e.code", (PILOT_GUILD, actor.id)
        )}
        result = []
        for code in assigned:
            xp = xp_by_code.get(code, 0)
            level = level_for(xp)
            result.append({"code": code, "xp": xp, "level": level,
                           "next_level_xp": LEVELS[level] if level < len(LEVELS) else None})
        return result

    @staticmethod
    def _leadership(db):
        # No evidence, text or per-member details in this aggregate; members = distinct contributors.
        counts = {r["code"]: dict(r) for r in db.execute("""
            SELECT e.code, COUNT(DISTINCT e.member) AS members,
              SUM(CASE WHEN r.event IS NULL THEN 1 ELSE 0 END) AS pending,
              SUM(CASE WHEN r.points>0 AND x.kind IS NULL THEN 1 ELSE 0 END) AS approved,
              SUM(CASE WHEN r.points=0 THEN 1 ELSE 0 END) AS rejected,
              SUM(CASE WHEN x.kind IS NOT NULL THEN 1 ELSE 0 END) AS reversed,
              SUM(COALESCE(r.points,0)+COALESCE(x.delta,0)) AS xp
            FROM staff_event e LEFT JOIN staff_review r ON r.guild=e.guild AND r.event=e.id
            LEFT JOIN staff_ledger x ON x.guild=e.guild AND x.event=e.id AND x.kind=-1
            WHERE e.guild=? GROUP BY e.code
        """, (PILOT_GUILD,))}
        return [counts.get(code, {"code":code, "members":0, "pending":0, "approved":0,
                                  "rejected":0, "reversed":0, "xp":0}) for code in RULES]

    def overview(self, actor, *, guild_roles):
        with self.store.connection() as db:
            db.execute("BEGIN")  # capabilities and private projections use the same SQLite snapshot.
            mapping, assigned, reviewer = self._rights(db, actor)
            roles = [{"code": code, "label": label, "scoreable": code in RULES,
                      "role_id": str(mapping[code]) if code in mapping else None,
                      "tiers": [{"tier": n, "points": points, "label": tier_label}
                                for n, (points, tier_label) in enumerate(zip((5,15,30), RULES.get(code, ())), 1)
                                if tier_label is not None]}
                     for code, label in ROLE_LABELS.items()]
            hist = self._page(db, mode="self", actor=actor, cursor=None)
            config = None
            if actor.owner:
                config = {"roles": guild_roles, "reviewer_ids": [str(r["member"]) for r in db.execute(
                    "SELECT member FROM staff_reviewer WHERE guild=? ORDER BY member", (PILOT_GUILD,))]}
            return {"guild_id": str(PILOT_GUILD), "actor_id": str(actor.id),
                    "capabilities": {"view": True, "register": bool(assigned and not reviewer),
                                     "review": reviewer, "configure": actor.owner},
                    "roles": roles, "assigned_codes": assigned,
                    "levels": [{"level": n, "xp": xp} for n, xp in enumerate(LEVELS, 1)],
                    "impact_options": [0,5,10], "progress": self._progress(db, actor, assigned),
                    "history": hist["events"], "history_next_cursor": hist["next_cursor"],
                    "leadership": self._leadership(db) if reviewer or actor.owner else [],
                    "config": config}

    def queue(self, actor, cursor):
        return self.history(actor, "queue", cursor)

    def history(self, actor, scope, cursor):
        with self.store.connection() as db:
            db.execute("BEGIN")
            _mapping, _assigned, reviewer = self._rights(db, actor)
            if scope != "self" and not reviewer:
                raise StaffForbidden("Seu usuário não está autorizado a revisar no piloto.")
            return self._page(db, mode=scope, actor=actor, cursor=cursor)

    def event(self, actor, event_id):
        with self.store.connection() as db:
            db.execute("BEGIN")
            _mapping, _assigned, reviewer = self._rights(db, actor)
            row = db.execute(EVENTS + " WHERE e.guild=? AND e.id=? AND (e.member=? OR ?)",
                             (PILOT_GUILD,event_id,actor.id,int(reviewer))).fetchone()
            if row is None:
                raise StaffNotFound("Registro não encontrado neste servidor.")
            return {"event": _event(row)}

    def rank(self, actor, code, period):
        month = now().astimezone(BRT).strftime("%Y-%m") if period == "monthly" else None
        with self.store.connection() as db:
            db.execute("BEGIN")
            self._rights(db, actor)
            # Sort by period XP but always display the cumulative progression level.
            period_xp = "SUM(CASE WHEN e.month=? THEN l.delta ELSE 0 END)" if month else "SUM(l.delta)"
            params = (month,PILOT_GUILD,code) if month else (PILOT_GUILD,code)
            rows = db.execute(
                "SELECT e.member," + period_xp + " AS xp,SUM(l.delta) AS total_xp "
                "FROM staff_event e JOIN staff_ledger l ON l.guild=e.guild AND l.event=e.id "
                "WHERE e.guild=? AND e.code=? GROUP BY e.member HAVING xp>0 ORDER BY xp DESC,e.member LIMIT 50", params,
            ).fetchall()
            # Like /staff rank, the personal level always uses cumulative XP.
            xp = db.execute("SELECT COALESCE(SUM(l.delta),0) FROM staff_event e JOIN staff_ledger l ON l.guild=e.guild "
                            "AND l.event=e.id WHERE e.guild=? AND e.member=? AND e.code=?",
                            (PILOT_GUILD,actor.id,code)).fetchone()[0]
            result = []
            previous, position = None, 0
            for n,row in enumerate(rows, 1):
                if row["xp"] != previous:
                    previous, position = row["xp"],n
                result.append({"member_id":str(row["member"]),"xp":row["xp"],
                               "level":level_for(row["total_xp"]),"position":position})
            return {"code":code,"month":month,"entries":result,"self":{"xp":xp,"level":level_for(xp)}}

    def run(self, route, actor, args, guild_roles):
        if route == "overview":
            return self.overview(actor, guild_roles=guild_roles)
        if route in ("queue", "history", "event", "rank"):
            return getattr(self, route)(actor, **args)
        if route == "register":
            event_id, created, suggested = self.store.register(PILOT_GUILD, actor.id, actor.role_ids, **args)
            return {"id":str(event_id), "created":created,"suggested":suggested}
        if route == "review":
            args = {"event": args["event_id"], **{k:v for k,v in args.items() if k != "event_id"}}
            return {"points":self.store.review(PILOT_GUILD,actor.id,**args)}
        if route == "reverse":
            return {"points":self.store.reverse(PILOT_GUILD,actor.id,args["event_id"],args["reason"])}
        if route in ("configure-role", "configure-reviewer"):
            if not actor.owner:
                raise StaffForbidden("Somente o dono deste servidor pode configurar a staff.")
            if route == "configure-role":
                if str(args["role_id"]) not in {r["id"] for r in guild_roles}:
                    raise StaffForbidden("Escolha um cargo comum deste servidor.")
                self.store.set_role(PILOT_GUILD,args["code"],args["role_id"],actor=actor.id)
            else:
                self.store.set_reviewer(PILOT_GUILD,args["member_id"],args["enabled"],actor=actor.id)
            return {"ok":True}
        raise StaffError("Operação inválida.")


class StaffApi:
    def __init__(self, *, environment, key, port, store, is_ready, get_guild, fetch_guild, onboarding=None, miniplayer_api=None):
        if environment != "staging":
            raise ValueError("A API staff é exclusiva do staging.")
        if not isinstance(key, str) or KEY.fullmatch(key) is None:
            raise ValueError("A credencial da API staff é inválida.")
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("A porta privada da API staff é inválida.")
        self._key, self._port = key, port
        self._ready, self._get_guild, self._fetch_guild = is_ready, get_guild, fetch_guild
        self._dashboard = StaffDashboard(store)
        self._onboarding = onboarding
        self._miniplayer_api = miniplayer_api
        self._runner = None
        self._concurrency = asyncio.Semaphore(4)

    def create_app(self):
        app = web.Application(client_max_size=8192)
        for route in ROUTES:
            # Bind fixed routes; no catchall service proxy.
            async def call(request, route=route):
                return await self._handle(request, route)
            app.router.add_post(PREFIX + "/" + route, call)
        if self._onboarding is not None:
            self._onboarding.mount(app)
        if self._miniplayer_api is not None:
            self._miniplayer_api.mount(app)
        return app

    async def start(self):
        if self._runner is not None:
            return
        runner = web.AppRunner(self.create_app(), access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", self._port).start()
        except BaseException:
            await runner.cleanup()
            raise
        self._runner = runner

    async def stop(self):
        runner, self._runner = self._runner, None
        if runner:
            await runner.cleanup()

    def _installed(self):
        guild = self._get_guild(PILOT_GUILD)
        return guild is not None and guild.id == PILOT_GUILD and not guild.unavailable

    async def _identity(self, actor_id, route, args):
        if not self._ready():
            return _error("discord_unavailable", 503)
        cached = self._get_guild(PILOT_GUILD)
        if cached is None or cached.id != PILOT_GUILD:
            return _error("forbidden", 403)
        if cached.unavailable:
            return _error("discord_unavailable",503)
        try:
            async with asyncio.timeout(7):
                guild = await self._fetch_guild(PILOT_GUILD)
                if guild.id != PILOT_GUILD or guild.unavailable:
                    return _error("discord_unavailable", 503)
                member = await guild.fetch_member(actor_id)
                if member.id != actor_id or member.guild.id != PILOT_GUILD or member.bot:
                    return _error("forbidden", 403)
                owner = guild.owner_id == actor_id
                roles = {role.id: role for role in guild.roles
                         if role.guild.id == PILOT_GUILD and not role.is_default() and not role.managed}
                actor = Actor(actor_id, frozenset(role.id for role in member.roles
                                                if role.id in roles and role.guild.id == PILOT_GUILD), owner)
                if route.startswith("configure-") and not owner:
                    return _error("forbidden",403)
                if route == "configure-reviewer" and args["enabled"]:
                    target = await guild.fetch_member(args["member_id"])
                    if target.id != args["member_id"] or target.guild.id != PILOT_GUILD or target.bot:
                        return _error("forbidden",403)
                guild_roles = [{"id":str(role.id),"name":role.name} for role in roles.values()] if owner else []
        except (discord.Forbidden,discord.NotFound):
            return _error("forbidden",403)
        except (discord.HTTPException,TimeoutError,OSError):
            return _error("discord_unavailable",503)
        if not self._ready() or not self._installed():
            return _error("discord_unavailable",503)
        return actor,guild_roles

    async def _handle(self, request, route):
        auth = request.headers.getall("Authorization", [])
        if len(auth) != 1:
            return _error("unauthorized",401)
        scheme, _, credential = auth[0].partition(" ")
        if scheme.lower() != "bearer" or KEY.fullmatch(credential) is None or not hmac.compare_digest(credential,self._key):
            return _error("unauthorized",401)
        if request.content_type != "application/json":
            return _error("invalid_request",400)
        try:
            body = await request.json(loads=lambda raw: json.loads(raw,object_pairs_hook=_unique_fields,parse_constant=_bad_constant))
            if not isinstance(body,dict) or set(body) != ROUTES[route] | {"guild_id","actor_id"}:
                return _error("invalid_request",400)
            guild_id = _snowflake(body["guild_id"])
            actor_id = _snowflake(body["actor_id"])
            args = _validate(route,body)
        except web.HTTPRequestEntityTooLarge:
            return _error("invalid_request",413)
        except (ValueError,RecursionError,UnicodeError,OverflowError,LookupError):
            return _error("invalid_request",400)
        if guild_id != PILOT_GUILD:
            return _error("forbidden",403)
        # Protect bot event loop and Discord rate limits against a saturated bridge.
        try:
            async with asyncio.timeout(0.5):
                await self._concurrency.acquire()
        except TimeoutError:
            return _error("unavailable",503)
        try:
            identity = await self._identity(actor_id,route,args)
            if isinstance(identity,web.Response):
                return identity
            actor,guild_roles = identity
            result = await asyncio.to_thread(self._dashboard.run,route,actor,args,guild_roles)
            return _json(result)
        except StaffForbidden as exc:
            return _error("forbidden",403,str(exc))
        except StaffNotFound as exc:
            return _error("not_found",404,str(exc))
        except StaffConflict as exc:
            return _error("conflict",409,str(exc))
        except StaffError as exc:
            return _error("invalid_request",400,str(exc))
        except (sqlite3.Error,OSError):
            return _error("unavailable",503)
        finally:
            self._concurrency.release()


def build_staff_api(settings, bot):
    """Entire listener stays absent when the staging-only feature is disabled."""
    if settings.environment != "staging" or not settings.staff_api_enabled:
        return None
    key = settings.staff_api_key
    other_credentials = {settings.discord_token, settings.site_api_key, settings.site_admin_api_key,
                         settings.christmas_site_api_key, settings.christmas_admin_api_key,
                         settings.ayla_minecraft_internal_token, settings.migration_engine_token,
                         getattr(settings,"dashboard_read_api_key",None)}
    if key in other_credentials:
        raise ValueError("Use uma credencial exclusiva para a API staff.")
    if settings.staff_api_port == settings.site_api_port:
        raise ValueError("A API staff requer uma porta separada da API do site.")
    store = StaffStore(staff_store_path(settings.levels_database_path))
    from bot.services.onboarding import build_onboarding
    onboarding = build_onboarding(settings,bot,store)
    from bot.services.miniplayer_api import build_miniplayer_api
    miniplayer_api = build_miniplayer_api(settings,bot)
    return StaffApi(environment=settings.environment,key=key,port=settings.staff_api_port,
                    store=store,onboarding=onboarding,miniplayer_api=miniplayer_api,
                    is_ready=bot.is_ready,get_guild=bot.get_guild,fetch_guild=bot.fetch_guild)
