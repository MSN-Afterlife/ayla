"""Read-only server-to-server dashboard bridge. Not part of the public site API."""
import asyncio
import hmac
import json
import re
from collections.abc import Awaitable, Callable

import discord
from aiohttp import web

PREFIX = "/internal/v1/dashboard"
MAX_GUILDS = 200
MAX_SNOWFLAKE = (1 << 64) - 1
API_KEY = re.compile(r"[A-Za-z0-9_-]{43,128}")
SNOWFLAKE = re.compile(r"[1-9][0-9]{16,19}")
HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def _snowflake(value: object) -> int | None:
    if not isinstance(value, str) or SNOWFLAKE.fullmatch(value) is None:
        return None
    parsed = int(value)
    return parsed if parsed <= MAX_SNOWFLAKE else None


def _json(value: dict, status: int = 200) -> web.Response:
    return web.json_response(value, status=status, headers=HEADERS)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate field")
        out[key] = value
    return out


class DashboardReadApi:
    def __init__(
        self,
        *,
        key: str,
        port: int,
        is_ready: Callable[[], bool],
        get_guild: Callable[[int], discord.Guild | None],
        fetch_guild: Callable[[int], Awaitable[discord.Guild]],
    ) -> None:
        if not isinstance(key, str) or API_KEY.fullmatch(key) is None:
            raise ValueError("A chave da API privada do dashboard é inválida.")
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("A porta privada do dashboard é inválida.")
        self._key = key
        self._port = port
        self._ready = is_ready
        self._get_guild = get_guild
        self._fetch_guild = fetch_guild
        self._runner: web.AppRunner | None = None

    def create_app(self) -> web.Application:
        app = web.Application(client_max_size=8192)
        app.router.add_post(PREFIX + "/installed", self._installed)
        app.router.add_post(PREFIX + "/authorize", self._authorize)
        return app

    async def start(self) -> None:
        if self._runner is not None:
            return
        runner = web.AppRunner(self.create_app(), access_log=None)
        await runner.setup()
        try:
            # Deployment must explicitly provide a private colocated tunnel, not a public binding.
            await web.TCPSite(runner, "127.0.0.1", self._port).start()
        except BaseException:
            await runner.cleanup()
            raise
        self._runner = runner

    async def stop(self) -> None:
        runner, self._runner = self._runner, None
        if runner is not None:
            await runner.cleanup()

    async def _read(self, request: web.Request, fields: set[str]) -> dict | web.Response:
        match = request.headers.getall("Authorization", [])
        if len(match) != 1:
            return _json({"error": "unauthorized"}, 401)
        scheme, _, value = match[0].partition(" ")
        if scheme.lower() != "bearer" or API_KEY.fullmatch(value) is None or not hmac.compare_digest(value, self._key):
            return _json({"error": "unauthorized"}, 401)
        if request.content_type != "application/json":
            return _json({"error": "invalid_request"}, 400)
        try:
            body = await request.json(loads=lambda raw: json.loads(raw, object_pairs_hook=_unique_fields))
        except web.HTTPRequestEntityTooLarge:
            return _json({"error": "request_too_large"}, 413)
        except (ValueError, RecursionError):
            return _json({"error": "invalid_request"}, 400)
        if not isinstance(body, dict) or set(body) != fields:
            return _json({"error": "invalid_request"}, 400)
        return body

    def _installed_guild(self, guild_id: int) -> discord.Guild | None:
        guild = self._get_guild(guild_id)
        if guild is None or guild.id != guild_id or guild.unavailable:
            return None
        return guild

    async def _installed(self, request: web.Request) -> web.Response:
        body = await self._read(request, {"guild_ids"})
        if isinstance(body, web.Response):
            return body
        guild_ids = body["guild_ids"]
        if not isinstance(guild_ids, list) or len(guild_ids) > MAX_GUILDS:
            return _json({"error": "invalid_request"}, 400)
        parsed = [_snowflake(raw) for raw in guild_ids]
        if any(guild_id is None for guild_id in parsed) or len(set(parsed)) != len(parsed):
            return _json({"error": "invalid_request"}, 400)
        if not self._ready():
            return _json({"error": "discord_unavailable"}, 503)
        return _json({
            "installed_guild_ids": [
                str(guild_id) for guild_id in parsed if guild_id is not None and self._installed_guild(guild_id) is not None
            ]
        })

    async def _authorize(self, request: web.Request) -> web.Response:
        body = await self._read(request, {"guild_id", "actor_id"})
        if isinstance(body, web.Response):
            return body
        guild_id = _snowflake(body["guild_id"])
        actor_id = _snowflake(body["actor_id"])
        if guild_id is None or actor_id is None:
            return _json({"error": "invalid_request"}, 400)
        if not self._ready():
            return _json({"error": "discord_unavailable"}, 503)
        if self._installed_guild(guild_id) is None:
            return _json({"authorized": False})
        try:
            async with asyncio.timeout(7):
                # Fetch a fresh guild holding owner and role permission definitions,
                # then get current membership in the same guild. Never use cached
                # membership or permissions from a different requested guild.
                fresh = await self._fetch_guild(guild_id)
                if fresh.id != guild_id or fresh.unavailable:
                    return _json({"error": "discord_unavailable"}, 503)
                actor = await fresh.fetch_member(actor_id)
        except (discord.Forbidden, discord.NotFound):
            return _json({"authorized": False})
        except (discord.HTTPException, TimeoutError, OSError):
            return _json({"error": "discord_unavailable"}, 503)
        if not self._ready() or self._installed_guild(guild_id) is None:
            return _json({"error": "discord_unavailable"}, 503)
        authorized = (
            actor.id == actor_id and actor.guild.id == guild_id
            and getattr(actor, "bot", True) is False
            and (actor.id == fresh.owner_id or actor.guild_permissions.administrator is True)
        )
        return _json({"authorized": authorized})


def build_dashboard_read_api(settings, bot) -> DashboardReadApi | None:
    """Only mount an explicit opt-in, independent staging listener."""
    if settings.environment != "staging" or not settings.dashboard_read_api_enabled:
        return None
    key = settings.dashboard_read_api_key
    if not isinstance(key, str) or API_KEY.fullmatch(key) is None:
        raise ValueError("Configure uma chave exclusiva da API privada do dashboard.")
    other_credentials = (
        settings.discord_token, settings.site_api_key, settings.site_admin_api_key,
        settings.christmas_site_api_key, settings.christmas_admin_api_key,
        settings.ayla_minecraft_internal_token, settings.migration_engine_token,
        settings.staff_api_key, settings.onboarding_api_key, settings.miniplayer_api_key,
    )
    if key in other_credentials:
        raise ValueError("Use uma credencial exclusiva para a API privada do dashboard.")
    port = settings.dashboard_read_api_port
    if port in (settings.site_api_port, settings.staff_api_port):
        raise ValueError("A API privada do dashboard requer uma porta separada.")
    return DashboardReadApi(
        key=key, port=port, is_ready=bot.is_ready,
        get_guild=bot.get_guild, fetch_guild=bot.fetch_guild,
    )
