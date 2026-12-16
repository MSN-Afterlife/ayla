"""Explicit public Discord channels and a bounded, background-only invite cache."""

import asyncio
import json
import logging
import os
import re
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from time import time

import discord

_LOG = logging.getLogger(__name__)
_SNOWFLAKE = re.compile(r"[1-9][0-9]{16,19}")
_INVITE_CODE = re.compile(r"[A-Za-z0-9-]{2,32}")
_MAX_CHANNELS = 12
_MAX_AGE_S = 86400
_REFRESH_S = 300
_RENEW_BEFORE_S = 900
_MAX_DESCRIPTION = 220
_PRIVATE_REFERENCES = re.compile(r"<(?:[#@][!&]?)\d+>|(?:https?://|discord\.gg/|discord(?:app)?\.com/)\S+", re.IGNORECASE)
_PUBLIC_DESCRIPTION = {
    "welcome": "Boas-vindas ao MSN Afterlife.",
    "avisos": "Comunicados e novidades da comunidade.",
    "bate-papo": "O chat geral da comunidade.",
    "cmd": "Canal para usar comandos da Ayla e de outros bots.",
    "mídias": "Espaço para compartilhar imagens, vídeos e outras mídias.",
    "artes": "Espaço para compartilhar artes e criações.",
}


def _public_description(channel: discord.TextChannel) -> str | None:
    # Called only after the channel passes the website's publish and visibility checks.
    topic = _PRIVATE_REFERENCES.sub(" ", channel.topic or "")
    topic = " ".join("".join(char if char.isprintable() else " " for char in topic).split())
    if topic:
        return topic[:_MAX_DESCRIPTION].rstrip()
    return _PUBLIC_DESCRIPTION.get(channel.name.rsplit("・", 1)[-1].strip().casefold())


@dataclass(frozen=True)
class InviteRecord:
    code: str
    expires_at: float


class SiteDirectory:
    def __init__(
        self,
        *,
        guild_id: str | None,
        channels: str | None,
        entry: str | None,
        path: Path,
        guild_provider: Callable[[], discord.Guild | None],
        fetch_invite: Callable[[str], Awaitable[discord.Invite]],
        clock: Callable[[], float] = time,
    ) -> None:
        ids = (channels or "").split(",")[:_MAX_CHANNELS + 1]
        ids = [value.strip() for value in ids]
        valid = (
            _SNOWFLAKE.fullmatch(guild_id or "")
            and _SNOWFLAKE.fullmatch(entry or "")
            and 0 < len(ids) <= _MAX_CHANNELS
            and all(_SNOWFLAKE.fullmatch(value) for value in ids)
            and len(set(ids)) == len(ids)
            and entry in ids
        )
        self.guild_id = int(guild_id) if valid else None
        self.channel_ids = frozenset(map(int, ids)) if valid else frozenset()
        self.entry_id = int(entry) if valid else None
        self._guild_provider = guild_provider
        self._fetch_invite = fetch_invite
        self._clock = clock
        self._path = path
        self._records: dict[int, InviteRecord] = {}
        self._valid: set[int] = set()
        self._loaded = False

    @property
    def enabled(self) -> bool:
        return self.guild_id is not None

    def _guild(self) -> discord.Guild | None:
        guild = self._guild_provider()
        if (
            guild is None or guild.id != self.guild_id or guild.unavailable
            or not guild.default_role or "INVITES_DISABLED" in guild.features
        ):
            return None
        return guild

    def _channels(self, guild: discord.Guild) -> list[discord.TextChannel]:
        # Use Discord's category and channel ordering; only explicitly published,
        # public text/announcement channels can be included.
        return [
            channel
            for category, children in guild.by_category()
            for channel in children
            if isinstance(channel, discord.TextChannel)
            and channel.id in self.channel_ids
            and channel.guild.id == guild.id
            and not channel.is_nsfw()
            and (category is None or not category.is_nsfw())
            and channel.permissions_for(guild.default_role).view_channel
        ]

    def payload(self) -> dict | None:
        guild = self._guild()
        if guild is None:
            return None
        now = self._clock()
        channels = []
        for channel in self._channels(guild):
            record = self._records.get(channel.id)
            url = None
            if record is not None and channel.id in self._valid and record.expires_at > now:
                url = f"https://discord.gg/{record.code}"
            channels.append({"id": str(channel.id), "name": channel.name, "description": _public_description(channel), "url": url})
        entry = next(
            ({"id": channel["id"], "name": channel["name"], "url": channel["url"]}
             for channel in channels if channel["id"] == str(self.entry_id)),
            None,
        )
        return {"ok": True, "entry": entry, "channels": channels}

    def _load(self) -> None:
        self._loaded = True
        try:
            with self._path.open(encoding="utf-8") as stream:
                data = json.loads(stream.read(32 * 1024))
            if data.get("guild") != self.guild_id:
                return
            raw = data.get("invites", {})
            if not isinstance(raw, dict):
                return
            now = self._clock()
            for identifier in self.channel_ids:
                row = raw.get(str(identifier))
                if not isinstance(row, dict):
                    continue
                code, expires = row.get("code"), row.get("expires_at")
                if (
                    isinstance(code, str) and _INVITE_CODE.fullmatch(code)
                    and type(expires) in (int, float) and now < expires <= now + _MAX_AGE_S + 60
                ):
                    self._records[identifier] = InviteRecord(code, expires)
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError, AttributeError):
            _LOG.warning("Site directory invite state could not be loaded")

    def _save(self) -> None:
        filename = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self._path.parent, delete=False,
            ) as stream:
                filename = stream.name
                json.dump(
                    {"guild": self.guild_id, "invites": {
                        str(identifier): {"code": record.code, "expires_at": record.expires_at}
                        for identifier, record in self._records.items()
                    }},
                    stream,
                )
            os.replace(filename, self._path)
        except OSError:
            _LOG.warning("Site directory invite state could not be saved")
        finally:
            if filename:
                try:
                    Path(filename).unlink(missing_ok=True)
                except OSError:
                    pass

    def _record(
        self, invite: discord.Invite, channel_id: int, *, from_creation: bool = False,
    ) -> InviteRecord | None:
        if (
            not _INVITE_CODE.fullmatch(invite.code or "")
            or getattr(invite.guild, "id", None) != self.guild_id
            or getattr(invite.channel, "id", None) != channel_id
        ):
            return None
        now = self._clock()
        expiry = invite.expires_at.timestamp() if invite.expires_at else None
        if expiry is None and from_creation and invite.created_at and invite.max_age:
            expiry = invite.created_at.timestamp() + invite.max_age
        if expiry is None or not now < expiry <= now + _MAX_AGE_S + 60:
            return None
        return InviteRecord(invite.code, expiry)

    async def refresh(self) -> None:
        """Only this background function can call Discord or mint invites."""
        guild = self._guild()
        if guild is None:
            self._valid.clear()
            return
        if not self._loaded:
            self._load()
        before = self._records.copy()
        channels = self._channels(guild)
        allowed = {channel.id for channel in channels}
        self._records = {key: row for key, row in self._records.items() if key in allowed}
        self._valid.intersection_update(allowed)
        for channel in channels:
            identifier = channel.id
            current = self._records.get(identifier)
            now = self._clock()
            if current and current.expires_at > now:
                try:
                    probe = await asyncio.wait_for(self._fetch_invite(current.code), timeout=8)
                except discord.NotFound:
                    self._valid.discard(identifier)
                    self._records.pop(identifier, None)
                except (discord.HTTPException, TimeoutError, OSError):
                    self._valid.discard(identifier)
                    continue  # A transient GET error is not a reason to mint a new link.
                else:
                    verified = self._record(probe, identifier)
                    if verified is None or verified.code != current.code:
                        self._valid.discard(identifier)
                        continue
                    self._records[identifier] = verified
                    self._valid.add(identifier)
                    if verified.expires_at - now > _RENEW_BEFORE_S:
                        continue
            else:
                self._records.pop(identifier, None)
                self._valid.discard(identifier)
            if not guild.me or not channel.permissions_for(guild.me).create_instant_invite:
                continue
            # Re-check cached channel permissions after the network probe before mint.
            if self._guild() is not guild or not any(c.id == identifier for c in self._channels(guild)):
                self._valid.discard(identifier)
                continue
            try:
                invite = await asyncio.wait_for(
                    channel.create_invite(
                        max_age=_MAX_AGE_S,
                        max_uses=0,
                        temporary=False,
                        unique=bool(current and current.expires_at > now),
                        reason="Ayla: diretório público do MSN Afterlife",
                    ),
                    timeout=8,
                )
            except (discord.HTTPException, TimeoutError, OSError):
                continue
            replacement = self._record(invite, identifier, from_creation=True)
            if replacement is not None:
                self._records[identifier] = replacement
                self._valid.add(identifier)
        if self._records != before:
            self._save()

    async def run(self, ready: Callable[[], bool]) -> None:
        while True:
            if ready():
                try:
                    await self.refresh()
                except Exception:
                    self._valid.clear()
                    _LOG.exception("Site directory invite refresh failed")
                await asyncio.sleep(_REFRESH_S)
            else:
                self._valid.clear()
                await asyncio.sleep(5)

