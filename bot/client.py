import asyncio
import logging

from bot.commands.christmas import setup_christmas_commands
from bot.services.christmas import CHRISTMAS, setup_christmas_store
from bot.services.seasonal_secret_santa import SeasonalSecretSanta
from bot.services.seasonal_mural import ChristmasMural
from bot.services.seasonal_gift_schedule import SeasonalGiftSchedule
import discord
from discord import app_commands
from discord.ext import commands
from discord.utils import utcnow

from bot.commands.basic import setup_basic_commands
from bot.commands.profile import setup_profile_commands
from bot.commands.discord_directory import setup_discord_directory_commands
from bot.commands.clickup import setup_clickup_commands
from bot.commands.announcements import setup_announcement_commands
from bot.commands.authdev import setup_authdev_commands
from bot.commands.chat_config import setup_chat_config_commands
from bot.commands.economy import setup_economy_commands
from bot.commands.help import setup_help_command
from bot.commands.interactions import setup_interaction_commands
from bot.commands.levels import setup_level_commands
from bot.commands.media import setup_media_commands
from bot.commands.migration import setup_migration_commands
from bot.commands.minecraft import setup_minecraft_commands
from bot.commands.music import setup_music_commands
from bot.commands.presence import setup_presence_commands
from bot.commands.presence import start_presence_rotation
from bot.commands.staging import setup_minecraft_auth_commands
from bot.commands.uno import setup_uno_commands
from bot.commands.bingo import setup_bingo_commands
from bot.commands.deathbattle import setup_deathbattle_commands
from bot.config import Settings
from bot.command_debug import setup_command_debug
from bot.events.messages import setup_message_events
from bot.services.chat_config import ChatConfigStore
from bot.services.minecraft_identity import MinecraftIdentityStore
from bot.services.staging_rbac import StagingRbacStore
from bot.services.site_api import SiteApiServer
from bot.services.dashboard_read_api import build_dashboard_read_api
from bot.services.staff_dashboard_api import build_staff_api
from bot.services.economy_write_gate import EconomyWriteGate
from bot.services.lastfm_service import LastFmService
from bot.services.lastfm_scrobble import LastFmScrobbler
from bot.commands.lastfm import setup_lastfm_commands


class AylaBot(commands.Bot):
    def __init__(self, settings: Settings, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # This is the explicit application bootstrap. A missing operational
        # state starts OPEN only here; a constructed gate elsewhere fails closed.
        self._economy_write_gate = EconomyWriteGate.bootstrap_open(settings.economy_write_gate_state_path)
        self._lastfm = LastFmService(settings)
        self._lastfm_scrobbler = LastFmScrobbler(self._lastfm)
        self._minecraft_identity_store = MinecraftIdentityStore(settings)
        self._seasonal = setup_christmas_store(settings) if settings.christmas_enabled else None
        self._santa_task = None
        self._gift_schedule_task = None
        portal = ("https://staging.msnafterlife.com/natal/" if settings.environment == "staging"
                  else "https://msnafterlife.online/natal/")
        self._christmas_mural = ChristmasMural(self, self._seasonal, CHRISTMAS, portal) if self._seasonal else None
        self._mural_task = None
        self._site_api = SiteApiServer(
            settings,
            self.is_ready,
            lastfm=self._lastfm,
            minecraft_store=self._minecraft_identity_store,
            write_gate=self._economy_write_gate,
            seasonal=self._seasonal,
            seasonal_guild_provider=self._seasonal_guild,
        ) if settings.site_api_enabled else None
        self._dashboard_read_api = build_dashboard_read_api(settings, self)
        self._staff_api = build_staff_api(settings, self)

    def _seasonal_guild(self) -> discord.Guild | None:
        configured = self._settings.christmas_guild_id
        return self.get_guild(configured) if configured else None

    async def setup_hook(self) -> None:
        if self._site_api:
            await self._site_api.start()
        dashboard_api = getattr(self, "_dashboard_read_api", None)
        if dashboard_api:
            await dashboard_api.start()
        staff_api = getattr(self, "_staff_api", None)
        if staff_api:
            await staff_api.start()
        music_service = getattr(self, "_music_service", None)
        if music_service:
            music_service.prepare_youtube_cookies()
            await music_service.connect_lavalink()
        self.loop.create_task(start_presence_rotation(self))
        if self._seasonal is not None and self._santa_task is None:
            self._santa_task = asyncio.create_task(self._watch_secret_santa())
        if self._seasonal is not None and self._gift_schedule_task is None:
            self._gift_schedule_task = asyncio.create_task(self._watch_scheduled_gifts())
        if self._christmas_mural is not None and self._mural_task is None:
            self._mural_task = asyncio.create_task(self._watch_christmas_mural())

    async def _watch_christmas_mural(self) -> None:
        await self.wait_until_ready()
        while not self.is_closed():
            if self.is_ready():
                try:
                    await self._christmas_mural.refresh()
                except Exception:
                    logging.getLogger(__name__).exception("Christmas mural refresh failed; will retry")
            await asyncio.sleep(30)

    async def _watch_secret_santa(self) -> None:
        await self.wait_until_ready()
        santa = SeasonalSecretSanta(self._seasonal)
        while not self.is_closed():
            if self._seasonal_guild() is not None and self.is_ready():
                try:
                    await asyncio.to_thread(santa.advance, CHRISTMAS)
                except Exception:
                    logging.getLogger(__name__).exception("Christmas Secret Santa timer failed; will retry")
            await asyncio.sleep(60)

    async def _watch_scheduled_gifts(self) -> None:
        await self.wait_until_ready()
        gifts = SeasonalGiftSchedule(self._seasonal)
        while not self.is_closed():
            guild = self._seasonal_guild()
            if guild is not None and self.is_ready():
                try:
                    async with asyncio.timeout(40):
                        await gifts.deliver_due(CHRISTMAS,guild)
                except Exception:
                    logging.getLogger(__name__).warning("Scheduled Christmas gifts will be retried")
            await asyncio.sleep(60)

    async def close(self) -> None:
        if self._gift_schedule_task is not None:
            self._gift_schedule_task.cancel()
            await asyncio.gather(self._gift_schedule_task, return_exceptions=True)
            self._gift_schedule_task = None
        if self._mural_task is not None:
            self._mural_task.cancel()
            await asyncio.gather(self._mural_task, return_exceptions=True)
            self._mural_task = None
        if self._santa_task is not None:
            self._santa_task.cancel()
            await asyncio.gather(self._santa_task, return_exceptions=True)
            self._santa_task = None
        music_service = getattr(self, "_music_service", None)
        if music_service:
            await music_service.close()
        dashboard_api = getattr(self, "_dashboard_read_api", None)
        if dashboard_api:
            await dashboard_api.stop()
        staff_api = getattr(self, "_staff_api", None)
        if staff_api:
            await staff_api.stop()
        if self._site_api:
            await self._site_api.stop()
        clickup_service = getattr(self, "_clickup_service", None)
        if clickup_service:
            await clickup_service.close()
        linear_service = getattr(self, "_linear_service", None)
        if linear_service:
            await linear_service.close()
        task_ai_service = getattr(self, "_task_ai_service", None)
        if task_ai_service:
            await task_ai_service.close()
        await self._lastfm.close()
        await super().close()

    async def on_wavelink_track_end(self, payload) -> None:
        music_service = getattr(self, "_music_service", None)
        if music_service:
            await music_service.handle_lavalink_end(payload.player, event_track=payload.track)

    async def on_wavelink_track_start(self, payload) -> None:
        music_service = getattr(self, "_music_service", None)
        if music_service and payload.player:
            await music_service.handle_lavalink_start(payload.player, payload.track)

    async def on_wavelink_node_ready(self, payload) -> None:
        music_service = getattr(self, "_music_service", None)
        if music_service:
            await music_service.handle_lavalink_node_ready(payload.resumed)

    async def on_wavelink_node_closed(self, node, disconnected) -> None:
        music_service = getattr(self, "_music_service", None)
        if music_service:
            music_service.handle_lavalink_node_lost("node closed")

    async def on_wavelink_node_disconnected(self, payload) -> None:
        music_service = getattr(self, "_music_service", None)
        if music_service:
            music_service.handle_lavalink_node_lost("node disconnected")

    async def on_wavelink_track_exception(self, payload) -> None:
        music_service = getattr(self, "_music_service", None)
        if music_service:
            await music_service.handle_lavalink_end(payload.player, error=payload.exception, event_track=payload.track)

    async def on_wavelink_track_stuck(self, payload) -> None:
        music_service = getattr(self, "_music_service", None)
        if music_service:
            await music_service.handle_lavalink_end(payload.player, error=RuntimeError("Lavalink track stuck"), event_track=payload.track)

    async def on_wavelink_websocket_closed(self, payload) -> None:
        music_service = getattr(self, "_music_service", None)
        if music_service and payload.player:
            await music_service.handle_lavalink_voice_closed(payload.player, payload.reason)


def create_bot(settings: Settings) -> commands.Bot:
    intents = discord.Intents.default()
    intents.message_content = True

    bot = AylaBot(settings, command_prefix=settings.command_prefix, intents=intents, help_command=None)
    bot._settings = settings
    if settings.environment == "staging":
        bot._staging_rbac = StagingRbacStore(settings.levels_database_path)
    bot._slash_synced = False
    bot.started_at = utcnow()
    chat_config = ChatConfigStore(settings.chat_config_path)

    @bot.event
    async def on_ready() -> None:
        if not bot._slash_synced:
            synced = await _sync_slash_commands(bot)
            bot._slash_synced = True
            names = ", ".join(command.name for command in synced)
            print(f"{len(synced)} comandos slash sincronizados: {names}")

        print(f"Bot conectado como {bot.user}")

    setup_basic_commands(bot)
    setup_profile_commands(bot)
    setup_discord_directory_commands(bot)
    if bot._seasonal is not None:
        setup_christmas_commands(bot, bot._seasonal)
    setup_presence_commands(bot, settings)
    bot._clickup_service = setup_clickup_commands(bot, settings)
    setup_announcement_commands(bot)
    setup_authdev_commands(bot, settings)
    setup_media_commands(bot, settings)
    setup_music_commands(bot, settings)
    setup_lastfm_commands(bot, bot._lastfm)
    setup_interaction_commands(bot, settings)
    setup_level_commands(bot, settings)
    setup_chat_config_commands(bot, chat_config)
    setup_economy_commands(bot, settings)
    setup_uno_commands(bot, settings)
    setup_bingo_commands(bot)
    setup_deathbattle_commands(bot)
    setup_help_command(bot, settings)
    setup_minecraft_commands(bot, bot._minecraft_identity_store)
    setup_migration_commands(bot, settings)
    if settings.environment == "staging":
        setup_minecraft_auth_commands(bot, settings, client=bot._migration_engine_client, rbac_store=bot._staging_rbac)
        from bot.commands.staff import setup_staff_commands

        setup_staff_commands(bot, settings)
    setup_message_events(bot, settings, chat_config)
    setup_command_debug(bot)
    return bot


async def _sync_slash_commands(bot: commands.Bot) -> list[app_commands.AppCommand]:
    local_commands = bot.tree.get_commands()
    bot.tree.clear_commands(guild=None)
    await bot.tree.sync()
    for command in local_commands:
        bot.tree.add_command(command)

    if bot.guilds:
        synced: list[app_commands.AppCommand] = []
        for guild in bot.guilds:
            guild_object = discord.Object(id=guild.id)
            bot.tree.copy_global_to(guild=guild_object)
            guild_synced = await bot.tree.sync(guild=guild_object)
            synced.extend(guild_synced)
            print(f"{len(guild_synced)} comandos slash sincronizados no servidor {guild.name} ({guild.id}).")

        return synced

    return await bot.tree.sync()
