"""Private opt-in staging pilot; control only a currently connected Ayla player.

No search, media source, URL, queue contents, voice recordings, or audio transfer.
The gateway supplies live voice state; every write additionally fetches the current
Discord member and then rechecks voice state inside the player's lock.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
import time
import unicodedata
from dataclasses import dataclass

import discord
from aiohttp import web

from bot.services.music_player import MusicError, _is_lavalink_voice, _voice_is_paused, _voice_is_playing

PILOT_GUILD = 1472950966113276068
PREFIX = "/internal/v1/miniplayer"
KEY = re.compile(r"[A-Za-z0-9_-]{43,128}")
REVISION = re.compile(r"[a-f0-9]{64}")
ID = re.compile(r"[1-9][0-9]{16,19}")
HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def _json(data, status=200):
    return web.json_response(data, status=status, headers=HEADERS)


def _id(value):
    if not isinstance(value, str) or not ID.fullmatch(value) or int(value) > (1 << 64) - 1:
        raise ValueError
    return int(value)


def _unique(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError("duplicate")
        data[key] = value
    return data


def _clean(value, length):
    if not isinstance(value, str):
        return ""
    return "".join(c for c in value if not unicodedata.category(c).startswith("C"))[:length].strip()


def _voice_connected(voice):
    return bool(voice.connected if _is_lavalink_voice(voice) else voice.is_connected())


def _allowed(guild, actor, channel):
    if actor is None or actor.bot or actor.guild.id != guild.id:
        return False
    state = actor.voice
    if not state or not state.channel or state.channel.id != channel.id or state.channel.guild.id != guild.id:
        return False
    # Same voice membership alone is not enough if current channel access was revoked.
    permissions = channel.permissions_for(actor)
    return bool(permissions.view_channel and permissions.connect)


@dataclass(frozen=True)
class Current:
    guild: object
    voice: object
    player: object
    revision: str
    paused: bool


class MiniplayerApi:
    def __init__(self, bot, key):
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise ValueError("Miniplayer requiere chave exclusiva de 43-128 caracteres.")
        self._bot = bot
        self._key = key
        self._nonce = secrets.token_bytes(32)
        self._skip_pending = None
        self._last_control = -100.0
        self._concurrency = asyncio.Semaphore(4)

    def mount(self, app):
        """Exactly two fixed paths on the existing private staging listener."""
        app.router.add_post(PREFIX + "/status", self.status)
        app.router.add_post(PREFIX + "/control", self.control)

    def create_app(self):
        # Isolated local test adapter; production code uses mount() only.
        app = web.Application(client_max_size=2048)
        self.mount(app)
        return app

    def _payload(self, actor_id, current=None):
        result = {"guild_id": str(PILOT_GUILD), "actor_id": str(actor_id), "active": bool(current)}
        if current:
            p = current.player
            track = p.current
            duration = track.duration if type(track.duration) is int and 0 < track.duration <= 604800 else None
            position = max(0, min(604800, int(p.current_position())))
            result.update(revision=current.revision, state="paused" if current.paused else "playing",
                          title=_clean(track.title, 160) or "Faixa atual", artist=_clean(track.artist, 120),
                          duration=duration, position=min(position, duration) if duration else position,
                          volume=max(0, min(200, p.volume_percent)))
        return result

    def _current(self, actor_id, fresh_member=None):
        bot = self._bot
        if not bot.is_ready() or bot.is_closed() or not bot.user:
            return None
        guild = bot.get_guild(PILOT_GUILD)
        music = getattr(bot, "_music_service", None)
        if guild is None or guild.id != PILOT_GUILD or guild.unavailable or not music:
            return None
        p = music.existing_player_for(PILOT_GUILD)
        voice = guild.voice_client
        if not p or not p.current or not voice or p._voice_client is not voice or not _voice_connected(voice):
            return None
        channel = voice.channel
        bot_member = guild.me
        if (not channel or channel.guild.id != PILOT_GUILD or voice.guild.id != PILOT_GUILD or
                not bot_member or bot_member.id != bot.user.id or not bot_member.voice or
                not bot_member.voice.channel or bot_member.voice.channel.id != channel.id):
            return None
        cached_member = guild.get_member(actor_id)
        if not cached_member or cached_member.id != actor_id or not _allowed(guild, cached_member, channel) or (fresh_member is not None and
                (fresh_member.id != actor_id or not _allowed(guild, fresh_member, channel))):
            return None
        paused = _voice_is_paused(voice)
        if not paused and not _voice_is_playing(voice):
            return None
        # Opaque revision, unique per current track and playback generation. Never exposes IDs
        # of provider media or Python memory addresses. Avoid stale skip after auto-advance.
        rev = hmac.digest(self._nonce, f"{id(p)}:{p._play_generation}:{id(p.current)}".encode(), "sha256").hex()
        if self._skip_pending == rev:
            return None
        return Current(guild, voice, p, rev, paused)

    async def _parse(self, request, control):
        auth = request.headers.getall("Authorization", [])
        if (len(auth) != 1 or not auth[0].startswith("Bearer ") or
                not KEY.fullmatch(auth[0][7:]) or not hmac.compare_digest(auth[0][7:], self._key)):
            return _json({"error": "unauthorized"}, 401)
        try:
            if request.content_type != "application/json" or request.query_string:
                raise ValueError
            raw = await request.read()
            if len(raw) > 2048:
                return _json({"error": "invalid"}, 413)
            params = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            if not isinstance(params, dict):
                raise ValueError
            fields = {"guild_id", "actor_id"}
            if control:
                fields |= {"action", "revision", "volume"}
            if set(params) != fields:
                raise ValueError
            guild_id, actor_id = _id(params["guild_id"]), _id(params["actor_id"])
            if guild_id != PILOT_GUILD:
                return _json({"error": "forbidden"}, 403)
            if control:
                action, revision, volume = params["action"], params["revision"], params["volume"]
                if action not in ("pause", "resume", "skip", "volume") or not isinstance(revision, str) or not REVISION.fullmatch(revision):
                    raise ValueError
                if action == "volume":
                    if type(volume) is not int or not 0 <= volume <= 200:
                        raise ValueError
                elif volume is not None:
                    raise ValueError
        except web.HTTPRequestEntityTooLarge:
            return _json({"error": "invalid"}, 413)
        except (ValueError, UnicodeError, RecursionError, TypeError, LookupError, OverflowError):
            return _json({"error": "invalid"}, 400)
        return actor_id, params

    async def status(self, request):
        parsed = await self._parse(request, False)
        if isinstance(parsed, web.Response):
            return parsed
        actor_id, _params = parsed
        # No remote fetch at poll cadence; use exact, ready voice gateway state.
        try:
            return _json(self._payload(actor_id, self._current(actor_id)))
        except Exception:
            return _json({"error": "unavailable"}, 503)

    async def control(self, request):
        parsed = await self._parse(request, True)
        if isinstance(parsed, web.Response):
            return parsed
        actor_id, params = parsed
        try:
            async with asyncio.timeout(0.5):
                await self._concurrency.acquire()
        except TimeoutError:
            return _json({"error": "unavailable"}, 503)
        try:
            async with asyncio.timeout(6):
                current = self._current(actor_id)
                if not current:
                    return _json({"error": "forbidden"}, 403)
                if not hmac.compare_digest(current.revision, params["revision"]):
                    return _json({"error": "conflict"}, 409)
                if time.monotonic() - self._last_control < 0.75:
                    return _json({"error": "rate_limited"}, 429)
                # Fetch the current member to detect removed roles or a removed user. The
                # fetched member's voice property still reads the actual current gateway state.
                member = await current.guild.fetch_member(actor_id)
                music = self._bot._music_service
                async with music.voice_lock_for(PILOT_GUILD):
                    async with current.player._advance_lock:
                        check = self._current(actor_id, member)
                        if not check:
                            return _json({"error": "forbidden"}, 403)
                        if check.player is not current.player or not hmac.compare_digest(check.revision, params["revision"]):
                            return _json({"error": "conflict"}, 409)
                        if time.monotonic() - self._last_control < 0.75:
                            return _json({"error": "rate_limited"}, 429)
                        self._last_control = time.monotonic()
                        p, voice, action = check.player, check.voice, params["action"]
                        if action in ("pause", "resume"):
                            if check.paused != (action == "resume"):
                                return _json({"error": "conflict"}, 409)
                            if _is_lavalink_voice(voice):
                                await voice.pause(action == "pause")
                            elif action == "pause":
                                voice.pause()
                            else:
                                voice.resume()
                            if action == "pause":
                                p.pause()
                            else:
                                p.resume()
                        elif action == "skip":
                            # Mark before awaiting the backend. If the write outcome is
                            # ambiguous, never reapply against the same revision.
                            self._skip_pending = check.revision
                            await p._skip_impl(voice)
                        else:
                            await p.set_volume_confirmed(params["volume"], voice)
                        return _json(self._payload(actor_id, self._current(actor_id, member)))
        except (discord.NotFound, discord.Forbidden):
            return _json({"error": "forbidden"}, 403)
        except MusicError:
            return _json({"error": "conflict"}, 409)
        except Exception:
            # Never disclose provider message, URLs or tokens; no retries on writes.
            return _json({"error": "unavailable"}, 503)
        finally:
            self._concurrency.release()


def build_miniplayer_api(settings, bot):
    if settings.environment != "staging" or not settings.staff_api_enabled or not settings.miniplayer_api_enabled:
        return None
    if settings.miniplayer_guild_id != PILOT_GUILD:
        raise ValueError("Miniplayer exige ID exato do servidor piloto.")
    key = settings.miniplayer_api_key
    others = {getattr(settings, name, None) for name in (
        "discord_token", "site_api_key", "site_admin_api_key", "staff_api_key",
        "christmas_site_api_key", "christmas_admin_api_key", "ayla_minecraft_internal_token",
        "migration_engine_token", "dashboard_read_api_key", "onboarding_api_key")}
    if key in others:
        raise ValueError("Miniplayer exige uma credencial exclusiva.")
    return MiniplayerApi(bot, key)
