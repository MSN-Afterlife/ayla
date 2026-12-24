import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from bot.client import _sync_slash_commands, create_bot
from bot.config import Settings
from bot.services.economy_service import EconomyService
from bot.services.level_service import LevelService
from bot.services.site_api import SiteApiServer

OLD, EXISTING, NEW, UNKNOWN = [100000000000000001+i for i in range(4)]
USER, PEER = 200000000000000001, 200000000000000002


def guild(id):
    return SimpleNamespace(id=id, name="Mesmo nome", unavailable=False)


def user(id, guild_id):
    return SimpleNamespace(id=id, guild=guild(guild_id), display_name=f"User {id}",
                           display_avatar=SimpleNamespace(url="https://example.org/avatar.png"),
                           mention=f"<@{id}>", guild_permissions=SimpleNamespace(administrator=True), bot=False)


class SharedWalletRollout(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.settings = Settings(
            "test", primary_guild_id=OLD, guild_onboard_ids=frozenset({NEW}),
            guild_legacy_ids=frozenset({EXISTING}), site_directory_guild_id=str(OLD),
            site_api_enabled=False, lavalink_enabled=False,
            levels_database_path=str(root / "levels.sqlite"),
            moderation_database_path=str(root / "moderation.sqlite"),
            economy_write_gate_state_path=str(root / "gate.json"),
            chat_config_path=str(root / "chat.json"),
            presence_config_path=str(root / "presence.json"),
            uno_monsters_path=str(root / "monsters.json"), lastfm_database_path=str(root / "lastfm.sqlite"),
            daily_direct_claim_enabled=True,
        )
        self.bot = create_bot(self.settings)
        self.economy = EconomyService(self.settings, self.bot._economy_write_gate)

    def ctx(self, name, guild_id):
        return SimpleNamespace(bot=self.bot, command=self.bot.get_command(name), guild=guild(guild_id) if guild_id else None,
                               interaction=None, author=user(USER, guild_id), send=AsyncMock())

    async def invoke(self, name, guild_id, *args):
        ctx = self.ctx(name, guild_id)
        self.assertTrue(await ctx.command.can_run(ctx))
        await ctx.command.callback(ctx, *args)
        return ctx

    async def test_same_wallet_and_daily_across_old_new_and_existing(self):
        self.economy.add_balance(USER, 500)
        self.economy.set_setting("daily_direct_claim_enabled", "false")
        ctx = await self.invoke("saldo", NEW)
        self.assertIn("`500`", ctx.send.await_args.kwargs["embed"].fields[0].value)
        old = await self.invoke("daily", OLD)
        self.assertEqual(old.send.await_args.kwargs["embed"].title, "Daily pelo site")
        await self.invoke("daily", NEW)
        # Once direct mode is restored for the legacy route, the same cooldown applies.
        self.economy.set_setting("daily_direct_claim_enabled", "true")
        repeat = await self.invoke("daily", EXISTING)
        self.assertEqual(repeat.send.await_args.kwargs["embed"].title, "Daily ja resgatado")
        await self.invoke("pagar", NEW, user(PEER, NEW), 100)
        self.assertEqual(self.economy.get_profile(USER).balance, 2000)
        self.assertEqual(self.economy.get_profile(PEER).balance, 100)
        existing = await self.invoke("saldo", EXISTING)
        self.assertIn("`2000`", existing.send.await_args.kwargs["embed"].fields[0].value)

    async def test_new_admin_cannot_change_global_wallet_or_config(self):
        for guild_id, name in (
            (NEW, "perfil"), (UNKNOWN, "pagar"), (None, "pagar"),
        ):
            self.assertFalse(await self.bot.can_run(self.ctx(name, guild_id)))
        self.assertTrue(await self.bot.can_run(self.ctx("saldo", None)))
        response = SimpleNamespace(is_done=lambda: False, send_message=AsyncMock())
        interaction = SimpleNamespace(guild_id=NEW, data={"name":"dailyconfig"}, response=response)
        self.assertFalse(await self.bot.tree.interaction_check(interaction))
        response.send_message.assert_awaited_once()

    async def test_local_rank_starts_fresh_but_contributes_to_global(self):
        xp = LevelService(self.settings)
        xp.add_xp(OLD, USER, "User", 200)
        self.assertEqual(xp.get_guild_profile(NEW, USER, "User").xp, 0)
        self.assertEqual(xp.get_global_profile(USER, "User").xp, 200)
        with patch.object(self.bot, "process_commands", new_callable=AsyncMock) as process:
            await self.bot.on_message(SimpleNamespace(guild=guild(UNKNOWN), author=user(USER, UNKNOWN), content="oi"))
            process.assert_not_awaited()
            await self.bot.on_message(SimpleNamespace(guild=guild(NEW), author=user(USER, NEW), content="oi"))
            process.assert_awaited_once()
        earned = xp.get_guild_profile(NEW, USER, "User").xp
        self.assertGreater(earned, 0)
        self.assertEqual(xp.get_guild_profile(OLD, USER, "User").xp, 200)
        self.assertEqual(xp.get_global_profile(USER, "User").xp, 200 + earned)

    async def test_slash_rank_defaults_to_current_guild_and_can_show_global(self):
        xp = LevelService(self.settings)
        xp.add_xp(OLD, USER, "User", 200)
        command = self.bot.tree.get_command("rank")
        self.assertIsNotNone(command)
        scope = next(param for param in command.parameters if param.name == "escopo")
        self.assertFalse(scope.required)
        self.assertEqual([choice.value for choice in scope.choices], ["local", "global"])
        interaction = SimpleNamespace(
            guild=guild(NEW), user=user(USER, NEW),
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch("bot.commands.levels.build_level_card", new_callable=AsyncMock) as card:
            await command.callback(interaction)
            self.assertEqual(card.await_args.args[1].xp, 0)
            self.assertIn("Rank local", card.await_args.args[2])
            await command.callback(interaction, next(c for c in scope.choices if c.value == "global"))
            self.assertEqual(card.await_args.args[1].xp, 200)
            self.assertEqual(card.await_args.args[2], "Rank global")

    async def test_retired_commands_and_aliases_are_not_registered(self):
        from bot.services.guild_rollout import RETIRED_DISCORD_COMMANDS, command_allowed

        for name in RETIRED_DISCORD_COMMANDS:
            self.assertIsNone(self.bot.get_command(name))
            self.assertIsNone(self.bot.tree.get_command(name))
            self.assertFalse(command_allowed(self.settings, OLD, name))
        for alias in ("configdaily", "dailymodo", "migracao", "anunciarayla", "announce",
                      "embedjson", "avisofile", "salvaraviso", "lynstatus", "aylastatus", "botstatus"):
            self.assertIsNone(self.bot.get_command(alias))
        for surviving in ("daily", "saldo", "rank"):
            self.assertIsNotNone(self.bot.tree.get_command(surviving))

    async def test_minecraft_auth_only_registered_on_exact_msn_id_in_staging(self):
        from bot.commands.staging import MSN_MINECRAFT_AUTH_GUILD_ID, _guard

        self.assertIsNone(self.bot.tree.get_command("minecraft").get_command("auth"))
        settings = replace(self.settings, environment="staging", guild_onboard_ids=frozenset(), guild_legacy_ids=frozenset())
        with patch("bot.client.setup_message_events"):
            stage = create_bot(settings)
        self.assertIsNone(stage.tree.get_command("minecraft").get_command("auth"))
        same_name_msn = guild(MSN_MINECRAFT_AUTH_GUILD_ID)
        same_name_other = guild(EXISTING)
        self.assertEqual(same_name_msn.name, same_name_other.name)
        with patch.object(type(stage), "guilds", [same_name_msn, same_name_other]), patch.object(stage.tree, "sync", AsyncMock(return_value=[])):
            await _sync_slash_commands(stage)
        self.assertIsNotNone(stage.tree.get_command("minecraft", guild=same_name_msn).get_command("auth"))
        self.assertIsNone(stage.tree.get_command("minecraft", guild=same_name_other).get_command("auth"))
        response = SimpleNamespace(is_done=lambda: False, send_message=AsyncMock())
        other = SimpleNamespace(guild=same_name_other, user=user(USER, EXISTING), response=response, followup=SimpleNamespace())
        self.assertFalse(await _guard(other, stage._staging_rbac))
        response.send_message.assert_awaited_once()

    async def test_sync_preserves_existing_and_limits_new_commands(self):
        with patch.object(type(self.bot), "guilds", [guild(OLD), guild(EXISTING), guild(NEW), guild(UNKNOWN)]), patch.object(self.bot.tree, "sync", AsyncMock(return_value=[])) as sync:
            await _sync_slash_commands(self.bot)
            self.assertEqual([c.kwargs["guild"].id for c in sync.await_args_list], [OLD, EXISTING, NEW])
        names = lambda gid: {c.name for c in self.bot.tree.get_commands(guild=guild(gid))}
        self.assertTrue({"saldo","daily","pagar","rank","rankglobal"} <= names(NEW))
        self.assertNotIn("dailyconfig", names(NEW))
        self.assertNotIn("dailyconfig", names(OLD))
        self.assertNotIn("dailyconfig", names(EXISTING))
        self.assertNotIn("rankglobal", names(OLD))

    async def test_onboard_music_commands_are_local_and_admin_tools_stay_retired(self):
        from bot.services.guild_rollout import ONBOARD_MUSIC_COMMANDS, command_allowed

        for name in ONBOARD_MUSIC_COMMANDS:
            self.assertTrue(command_allowed(self.settings, NEW, name), name)
            self.assertFalse(command_allowed(self.settings, UNKNOWN, name), name)
            self.assertFalse(command_allowed(self.settings, None, name), name)
        for name in ("musiccheck", "statusgeral", "addmoney", "lyrics", "autoplay"):
            self.assertFalse(command_allowed(self.settings, NEW, name), name)
        self.assertTrue(await self.bot.can_run(self.ctx("p", NEW)))
        self.assertFalse(await self.bot.can_run(self.ctx("p", UNKNOWN)))
        with patch.object(type(self.bot), "guilds", [guild(OLD), guild(EXISTING), guild(NEW), guild(UNKNOWN)]), patch.object(self.bot.tree, "sync", AsyncMock(return_value=[])):
            await _sync_slash_commands(self.bot)
        self.assertTrue(ONBOARD_MUSIC_COMMANDS <= {c.name for c in self.bot.tree.get_commands(guild=guild(NEW))})

    async def test_primary_lookup_and_internal_stats_fail_closed(self):
        with patch.object(self.bot, "get_guild", return_value=guild(NEW)):
            self.assertIsNone(self.bot._select_primary_guild())
        service = Mock()
        api = SiteApiServer(replace(self.settings, site_admin_api_key="test-only"), lambda: True,
                            moderation_service=service, bot_info_provider=lambda: {"guildId": None})
        req = SimpleNamespace(headers={"Authorization":"Bearer test-only"})
        self.assertEqual((await api._moderation_stats(req)).status, 503)
        service.get_stats.assert_not_called()

    def test_conflicts_missing_primary_and_wrong_directory_are_rejected(self):
        for override in ({"primary_guild_id": None}, {"primary_guild_id": NEW},
                         {"guild_legacy_ids": frozenset({NEW})}, {"site_directory_guild_id": str(NEW)}):
            with self.subTest(override=override), self.assertRaises(RuntimeError):
                create_bot(replace(self.settings, **override))
