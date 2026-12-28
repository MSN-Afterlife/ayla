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
from bot.commands.moderation import setup_moderation_commands
from bot.commands.music import setup_music_commands
from bot.commands.presence import setup_presence_commands
from bot.commands.presence import start_presence_rotation
from bot.commands.staging import MSN_MINECRAFT_AUTH_GUILD_ID, setup_minecraft_auth_commands
from bot.commands.uno import setup_uno_commands
from bot.commands.bingo import setup_bingo_commands
from bot.config import Settings, validate_runtime_settings
from bot.services.guild_rollout import RETIRED_DISCORD_COMMANDS, command_allowed, guild_mode
from bot.command_debug import setup_command_debug
from bot.events.messages import setup_message_events
from bot.services.chat_config import ChatConfigStore
from bot.services.minecraft_identity import MinecraftIdentityStore
from bot.services.moderation_embed_config import ModerationEmbedConfigStore
from bot.services.moderation_service import ModerationService
from bot.services.staging_rbac import StagingRbacStore
from bot.services.site_api import SiteApiServer
from bot.services.dashboard_read_api import DashboardReadApi
from bot.services.economy_write_gate import EconomyWriteGate
from bot.services.lastfm_service import LastFmService
from bot.services.lastfm_scrobble import LastFmScrobbler
from bot.commands.lastfm import setup_lastfm_commands


class GuildRolloutCommandTree(app_commands.CommandTree):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        settings = self.client._settings
        command = interaction.data.get("name", "") if interaction.data else ""
        if command_allowed(settings, interaction.guild_id, command):
            return True
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "Esse comando não está disponível neste servidor.", ephemeral=True,
            )
        return False


class AylaBot(commands.Bot):
    def __init__(self, settings: Settings, *args, **kwargs) -> None:
        super().__init__(*args, tree_cls=GuildRolloutCommandTree, **kwargs)
        self._settings = settings
        self._rollout_synced_guilds: set[int] = set()
        # This is the explicit application bootstrap. A missing operational
        # state starts OPEN only here; a constructed gate elsewhere fails closed.
        self._economy_write_gate = EconomyWriteGate.bootstrap_open(settings.economy_write_gate_state_path)
        self._lastfm = LastFmService(settings)
        self._lastfm_scrobbler = LastFmScrobbler(self._lastfm)
        self._minecraft_identity_store = MinecraftIdentityStore(settings)
        self._moderation_service = ModerationService(settings.moderation_database_path)
        self._moderation_embeds = ModerationEmbedConfigStore(
            settings.moderation_embeds_path,
            settings.moderation_assets_dir,
        )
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
            moderation_embeds=self._moderation_embeds,
            moderation_service=self._moderation_service,
            bot_info_provider=self._bot_site_info,
            seasonal=self._seasonal,
            seasonal_guild_provider=self._seasonal_guild,
            guild_provider=self._select_primary_guild,
            directory_invite_lookup=self.fetch_invite,
            bot_user_id_provider=lambda: self.user.id if self.user else None,
        ) if settings.site_api_enabled else None
        self._dashboard_read_api = None
        key, port = settings.dashboard_read_api_key, settings.dashboard_read_api_port
        if key and port is not None:
            if key in (settings.site_admin_api_key, settings.site_api_key, settings.discord_token):
                raise ValueError("Use uma credencial exclusiva para a API privada do dashboard.")
            self._dashboard_read_api = DashboardReadApi(
                key=key, port=port, is_ready=self.is_ready,
                get_guild=self.get_guild, fetch_guild=self.fetch_guild,
            )

    def _bot_site_info(self) -> dict:
        guild = self._select_primary_guild()
        return {
            "guildId": guild.id if guild else None,
            "guildName": guild.name if guild else None,
            "guildIconUrl": guild.icon.replace(format="png", size=256).url if guild and guild.icon else None,
            "botAvatarUrl": self.user.display_avatar.replace(format="png", size=256).url if self.user else None,
        }

    def _seasonal_guild(self) -> discord.Guild | None:
        configured = self._settings.primary_guild_id
        return self.get_guild(configured) if configured else None

    def _select_primary_guild(self) -> discord.Guild | None:
        configured = self._settings.primary_guild_id
        guild = self.get_guild(configured) if configured else None
        return guild if guild is not None and guild.id == configured and not guild.unavailable else None

    async def setup_hook(self) -> None:
        if self._site_api:
            await self._site_api.start()
        dashboard_api = getattr(self, "_dashboard_read_api", None)
        if dashboard_api:
            await dashboard_api.start()
        music_service = getattr(self, "_music_service", None)
        if music_service:
            music_service.prepare_youtube_cookies()
            if not await music_service.connect_lavalink():
                music_service.start_lavalink_startup_recovery()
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
        if self._site_api:
            await self._site_api.stop()
        clickup_service = getattr(self, "_clickup_service", None)
        if clickup_service:
            await clickup_service.close()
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
    if settings.guild_onboard_ids or settings.guild_legacy_ids:
        validate_runtime_settings(settings)
    intents = discord.Intents.default()
    intents.message_content = True

    bot = AylaBot(settings, command_prefix=settings.command_prefix, intents=intents, help_command=None)
    if settings.environment == "staging":
        bot._staging_rbac = StagingRbacStore(settings.levels_database_path)
    bot._slash_synced = False
    bot.started_at = utcnow()
    chat_config = ChatConfigStore(settings.chat_config_path)

    sync_lock = asyncio.Lock()

    async def sync_commands() -> None:
        async with sync_lock:
            if settings.guild_onboard_ids or not bot._slash_synced:
                synced = await _sync_slash_commands(bot)
                bot._slash_synced = True
                if synced:
                    names = ", ".join(command.name for command in synced)
                    print(f"{len(synced)} comandos slash sincronizados: {names}")

    @bot.event
    async def on_ready() -> None:
        await sync_commands()
        print(f"Bot conectado como {bot.user}")

    @bot.event
    async def on_guild_join(guild: discord.Guild) -> None:
        if settings.guild_onboard_ids and guild_mode(settings, guild.id) != "blocked":
            await sync_commands()

    @bot.event
    async def on_guild_available(guild: discord.Guild) -> None:
        if settings.guild_onboard_ids and bot.is_ready() and guild_mode(settings, guild.id) != "blocked":
            await sync_commands()

    @bot.event
    async def on_guild_remove(guild: discord.Guild) -> None:
        bot._rollout_synced_guilds.discard(guild.id)

    @bot.check
    async def check_guild_scope(ctx: commands.Context) -> bool:
        return command_allowed(
            settings, ctx.guild.id if ctx.guild else None,
            ctx.command.qualified_name if ctx.command else "",
        )

    setup_basic_commands(bot)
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
    if settings.ai_chat_enabled:
        setup_chat_config_commands(bot, chat_config)
    setup_economy_commands(bot, settings)
    setup_uno_commands(bot, settings)
    setup_bingo_commands(bot)
    setup_help_command(bot, settings)
    setup_minecraft_commands(bot, bot._minecraft_identity_store)
    setup_moderation_commands(
        bot,
        settings,
        moderation_service=bot._moderation_service,
        embed_store=bot._moderation_embeds,
    )
    setup_migration_commands(bot, settings)
    if settings.environment == "staging":
        setup_minecraft_auth_commands(bot, settings, client=bot._migration_engine_client, rbac_store=bot._staging_rbac)
    for retired in RETIRED_DISCORD_COMMANDS:
        bot.remove_command(retired)  # discord.py also removes prefix aliases.
        bot.tree.remove_command(retired)
    setup_message_events(bot, settings, chat_config)
    setup_command_debug(bot)
    return bot


def _apply_minecraft_auth_guild_override(bot: commands.Bot, target: discord.Object) -> None:
    group = getattr(bot, "_restricted_minecraft_auth_group", None)
    if group is not None and target.id == MSN_MINECRAFT_AUTH_GUILD_ID:
        bot.tree.add_command(group, guild=target, override=True)


async def _sync_slash_commands(bot: commands.Bot) -> list[app_commands.AppCommand]:
    if bot._settings.guild_onboard_ids:
        synced = []
        for guild in bot.guilds:
            mode = guild_mode(bot._settings, guild.id)
            if mode == "blocked" or guild.unavailable or guild.id in bot._rollout_synced_guilds:
                continue
            target = discord.Object(id=guild.id)
            if mode == "onboard":
                bot.tree.clear_commands(guild=target)
                for command in bot.tree.get_commands():
                    if command_allowed(bot._settings, guild.id, command.name):
                        bot.tree.add_command(command, guild=target)
            else:
                bot.tree.copy_global_to(guild=target)
                bot.tree.remove_command("rankglobal", guild=target)
            _apply_minecraft_auth_guild_override(bot, target)
            synced.extend(await bot.tree.sync(guild=target))
            bot._rollout_synced_guilds.add(guild.id)
        return synced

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
            _apply_minecraft_auth_guild_override(bot, guild_object)
            guild_synced = await bot.tree.sync(guild=guild_object)
            synced.extend(guild_synced)
            print(f"{len(guild_synced)} comandos slash sincronizados no servidor {guild.name} ({guild.id}).")

        return synced

    return await bot.tree.sync()
