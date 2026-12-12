"""Persist and refresh an explicitly authorized Discord tree board."""
import asyncio
from dataclasses import dataclass
import logging
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import discord

from .seasonal import SeasonalError
from .seasonal_trees import GLOBAL, SeasonalTrees
from .seasonal_tree_image import render_tree


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class MuralLocation:
    guild: int
    channel: int
    message: int
    revision: int
    phase: str


class MuralConfig:
    def __init__(self, store):
        self.store = store

    def initialize(self):
        with self.store.transaction() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS seasonal_mural(
                event TEXT PRIMARY KEY REFERENCES seasonal_event(id), guild INTEGER NOT NULL,
                channel INTEGER NOT NULL, message INTEGER NOT NULL, revision INTEGER NOT NULL,
                phase TEXT NOT NULL, actor INTEGER NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS seasonal_mural_audit(
                id INTEGER PRIMARY KEY, event TEXT NOT NULL REFERENCES seasonal_event(id),
                actor INTEGER NOT NULL, operation TEXT NOT NULL, channel INTEGER NOT NULL,
                message INTEGER NOT NULL, timestamp TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            c.execute("INSERT OR IGNORE INTO seasonal_schema_version VALUES(7)")

    def find(self, event):
        with self.store.transaction(write=False) as c:
            row = c.execute("SELECT guild,channel,message,revision,phase FROM seasonal_mural WHERE event=?",
                            (event,)).fetchone()
            return MuralLocation(**row) if row else None

    def enable(self, event, actor, location):
        with self.store.transaction() as c:
            if c.execute("""INSERT OR IGNORE INTO seasonal_mural VALUES(?,?,?,?,?,?,?)""",
                         (event, location.guild, location.channel, location.message, location.revision,
                          location.phase, actor)).rowcount != 1:
                raise SeasonalError("mural_already_configured")
            c.execute("""INSERT INTO seasonal_mural_audit(event,actor,operation,channel,message)
                VALUES(?,?,'publish',?,?)""", (event, actor, location.channel, location.message))

    def update(self, event, location, revision, phase):
        with self.store.transaction() as c:
            return c.execute("""UPDATE seasonal_mural SET revision=?,phase=?
                WHERE event=? AND guild=? AND channel=? AND message=? AND revision=? AND phase=?""",
                (revision, phase, event, location.guild, location.channel, location.message,
                 location.revision, location.phase)).rowcount == 1

    def disable(self, event, actor, location):
        with self.store.transaction() as c:
            changed = c.execute("""DELETE FROM seasonal_mural WHERE event=? AND guild=? AND channel=? AND message=?""",
                             (event, location.guild, location.channel, location.message)).rowcount == 1
            if changed:
                c.execute("""INSERT INTO seasonal_mural_audit(event,actor,operation,channel,message)
                    VALUES(?,?,'stop',?,?)""", (event, actor, location.channel, location.message))
            return changed


class ChristmasMural:
    def __init__(self, bot, store, event, portal):
        self.bot = bot
        self.cfg = MuralConfig(store)
        self.tree = SeasonalTrees(store)
        self.event = event
        url = urlsplit(portal)
        search = [(key,value) for key,value in parse_qsl(url.query, keep_blank_values=True) if key != "arvore"]
        self.community_portal = urlunsplit(url._replace(query=urlencode([*search, ("arvore", "msn")])))
        self.lock = asyncio.Lock()

    def _embed(self, tree):
        label = {"draft": "Em preparação", "scheduled": "Abre em breve", "active": "Aberto",
                 "settlement": "Encerrado", "archived": "Arquivado"}.get(tree["state"], "Indisponível")
        capacity = tree["height"] ** 2 + sum(len(a["points"]) for a in tree.get("areas", ()))
        occupied = len(tree["placements"]) + len(tree.get("scene", ()))
        action = "Decorar a árvore do MSN" if tree["state"] == "active" else "Ver a árvore do MSN"
        embed = discord.Embed(title="🎄 Árvore comunitária do MSN",
            url=self.community_portal, description=f"**{label}** · {occupied}/{capacity} enfeites.\n"
            f"[{action}]({self.community_portal})",
            color=0x1269B0)
        embed.set_image(url="attachment://arvore-msn.png")
        return embed

    async def _image(self, tree):
        return discord.File(await asyncio.to_thread(render_tree, tree), filename="arvore-msn.png")

    def _is_own(self, message):
        return self.bot.user is not None and message.author.id == self.bot.user.id

    async def _channel(self, guild, channel_id):
        channel = guild.get_channel(channel_id)
        if channel is None:
            channel = await guild.fetch_channel(channel_id)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
            raise SeasonalError("mural_invalid_channel")
        return channel

    async def publish(self, channel, actor):
        guild = self.bot._seasonal_guild()
        if guild is None or channel.guild.id != guild.id:
            raise SeasonalError("mural_invalid_channel")
        async with self.lock:
            if await asyncio.to_thread(self.cfg.find, self.event):
                raise SeasonalError("mural_already_configured")
            tree = await asyncio.to_thread(self.tree.read, self.event, None, GLOBAL)
            message = await channel.send(embed=self._embed(tree), file=await self._image(tree),
                                         allowed_mentions=discord.AllowedMentions.none())
            try:
                await message.pin(reason="Árvore comunitária configurada pela moderação")
                location = MuralLocation(guild.id, channel.id, message.id, tree["revision"], tree["state"])
                await asyncio.to_thread(self.cfg.enable, self.event, actor, location)
            except Exception:
                # Only clean up the provisional message created by this explicit operation.
                try:
                    await message.delete()
                except discord.HTTPException:
                    log.warning("Failed to clean up a provisional Christmas board message")
                raise
            return message.jump_url

    async def stop(self, actor):
        async with self.lock:
            current = await asyncio.to_thread(self.cfg.find, self.event)
            if current is None:
                return False
            guild = self.bot._seasonal_guild()
            if guild is None or guild.id != current.guild:
                raise SeasonalError("mural_invalid_channel")
            try:
                channel = await self._channel(guild, current.channel)
                message = await channel.fetch_message(current.message)
                if self._is_own(message) and message.pinned:
                    await message.unpin(reason="Árvore comunitária desativada pela moderação")
            except (discord.NotFound, discord.Forbidden):
                # Pause edits even when an old channel/message was removed or is no longer accessible.
                pass
            return await asyncio.to_thread(self.cfg.disable, self.event, actor, current)

    async def refresh(self):
        async with self.lock:
            guild = self.bot._seasonal_guild()
            current = await asyncio.to_thread(self.cfg.find, self.event)
            if guild is None or current is None or guild.id != current.guild:
                return False
            tree = await asyncio.to_thread(self.tree.read, self.event, None, GLOBAL)
            if (current.revision, current.phase) == (tree["revision"], tree["state"]):
                return False
            try:
                channel = await self._channel(guild, current.channel)
                message = await channel.fetch_message(current.message)
                if not self._is_own(message) or not message.pinned:
                    return False
                await message.edit(embed=self._embed(tree), attachments=[await self._image(tree)],
                                   allowed_mentions=discord.AllowedMentions.none())
            except (discord.NotFound, discord.Forbidden):
                # No auto-recreation or channel fallbacks; moderator must republish.
                return False
            return await asyncio.to_thread(self.cfg.update, self.event, current, tree["revision"], tree["state"])
