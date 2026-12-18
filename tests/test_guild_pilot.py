import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bot.client import _sync_slash_commands, create_bot
from bot.config import Settings
from bot.services.level_service import LevelService

MAIN = 100000000000000001
A, B, UNKNOWN = 100000000000000002, 100000000000000003, 100000000000000004
USER, OTHER = 200000000000000001, 200000000000000002


def guild(id):
    return SimpleNamespace(id=id, name="Mesmo nome", unavailable=False)


def member(user_id, guild_id, *, admin=False):
    return SimpleNamespace(id=user_id, guild=guild(guild_id), bot=False, display_name=f"Teste {user_id}",
                           mention=f"<@{user_id}>", display_avatar=SimpleNamespace(url="https://example.org/avatar.png"),
                           guild_permissions=SimpleNamespace(administrator=admin, manage_guild=admin))


def response():
    return SimpleNamespace(is_done=lambda: False, send_message=AsyncMock(), edit_message=AsyncMock())


class GuildPilotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.settings = Settings(
            discord_token="test", openai_api_key="test-only-not-used", environment="staging", primary_guild_id=MAIN,
            guild_economy_pilot_ids=frozenset({A, B}), site_api_enabled=False, lavalink_enabled=False,
            lastfm_enabled=False, levels_database_path=str(root / "bot.sqlite"),
            moderation_database_path=str(root / "moderation.sqlite"),
            economy_write_gate_state_path=str(root / "gate.json"), chat_config_path=str(root / "chat.json"),
            presence_config_path=str(root / "presence.json"), uno_monsters_path=str(root / "uno.json"),
            lastfm_database_path=str(root / "lastfm.sqlite"), profile_background_storage_path=str(root / "bg"),
        )
        self.bot = create_bot(self.settings)
        self.router = self.bot._guild_economies

    def context(self, name, guild_id, *, admin=False):
        return SimpleNamespace(bot=self.bot, interaction=None, command=self.bot.get_command(name), guild=guild(guild_id) if guild_id else None,
                               author=member(USER, guild_id, admin=admin), send=AsyncMock())

    async def run_prefix_callback(self, name, guild_id, *args, admin=False):
        ctx = self.context(name, guild_id, admin=admin)
        self.assertTrue(await ctx.command.can_run(ctx))
        await ctx.command.callback(ctx, *args)
        return ctx

    async def test_daily_pay_and_balance_use_real_command_callbacks(self):
        self.router.resolve(MAIN).add_balance(USER, 77)
        a = await self.run_prefix_callback("daily", A)
        self.assertEqual(a.send.await_args.kwargs["embed"].title, "Daily resgatado")
        double = await self.run_prefix_callback("daily", A)
        self.assertEqual(double.send.await_args.kwargs["embed"].title, "Daily ja resgatado")
        await self.run_prefix_callback("pagar", A, member(OTHER, A), 100)
        initial = await self.run_prefix_callback("saldo", B)
        self.assertIn("`0`", initial.send.await_args.kwargs["embed"].fields[0].value)
        await self.run_prefix_callback("daily", B)
        self.assertEqual(self.router.resolve(A).get_profile(USER).balance, 1500)
        self.assertEqual(self.router.resolve(A).get_profile(OTHER).balance, 100)
        self.assertEqual(self.router.resolve(B).get_profile(USER).balance, 1600)
        self.assertEqual(self.router.resolve(B).get_profile(OTHER).balance, 0)
        self.assertEqual(self.router.resolve(MAIN).get_profile(USER).balance, 77)
        blocked = await self.run_prefix_callback("pagar", A, member(OTHER, B), 5)
        self.assertIn("não pertence", blocked.send.await_args.args[0])

    async def test_unregistered_homonym_and_dm_are_denied_and_other_modules_not_exposed(self):
        for guild_id, name in ((UNKNOWN, "daily"), (None, "daily"), (A, "dailyconfig"), (B, "leaderboardglobal")):
            ctx = self.context(name, guild_id)
            with self.subTest(guild_id=guild_id, name=name):
                self.assertFalse(await self.bot.can_run(ctx))
        for guild_id, name, allowed in ((A, "pagar", True), (B, "perfil", False),
                                       (B, "natal", False), (UNKNOWN, "daily", False), (None, "daily", False)):
            interaction = SimpleNamespace(guild_id=guild_id, data={"name": name}, response=response())
            self.assertEqual(await self.bot.tree.interaction_check(interaction), allowed)
        for invalid in (None, UNKNOWN):
            with self.assertRaises(ValueError):
                self.router.resolve(invalid)

    async def test_admin_is_bound_to_channel_guild_and_xp_stays_local(self):
        regular = self.context("addmoney", A)
        self.assertFalse(await regular.command.can_run(regular))
        await self.run_prefix_callback("addmoney", A, member(OTHER, A), 10, admin=True)
        await self.run_prefix_callback("addxp", A, member(OTHER, A), 50, admin=True)
        msg = SimpleNamespace(guild=guild(B), author=member(OTHER, B), content="oi")
        with patch.object(self.bot, "process_commands", new_callable=AsyncMock) as process:
            await self.bot.on_message(msg)
            process.assert_awaited_once_with(msg)
        levels = LevelService(self.settings)
        self.assertEqual(levels.get_guild_profile(A, OTHER, "X").xp, 50)
        self.assertGreater(levels.get_guild_profile(B, OTHER, "X").xp, 0)
        self.assertEqual(levels.get_global_profile(OTHER, "X").xp, 0)
        self.assertEqual(self.router.resolve(B).get_profile(OTHER).balance, 0)

    async def test_delayed_bet_callback_is_scoped_and_settles_once(self):
        a = self.router.resolve(A)
        a.add_balance(USER, 100)
        a.add_balance(OTHER, 100)
        ctx = await self.run_prefix_callback("apostar", A, member(OTHER, A), 10)
        view = ctx.send.await_args.kwargs["view"]
        fake = SimpleNamespace(user=member(OTHER, B), guild_id=B, response=response())
        self.assertFalse(await view.interaction_check(fake))
        valid = SimpleNamespace(user=member(OTHER, A), guild_id=A, response=response())
        self.assertTrue(await view.interaction_check(valid))
        with patch("bot.commands.economy.random.sample", return_value=(ctx.author, valid.user)):
            await view.accept.callback(valid)
            await view.accept.callback(valid)
        self.assertEqual((a.get_profile(USER).balance, a.get_profile(OTHER).balance), (110, 90))
        self.assertEqual(self.router.resolve(B).get_profile(USER).balance, 0)

    async def test_coinflip_and_blackjack_debit_only_the_selected_guild(self):
        a, b = self.router.resolve(A), self.router.resolve(B)
        a.add_balance(USER, 100)
        b.add_balance(USER, 100)

        with patch("bot.commands.economy.random.choice", return_value="coroa"), patch("bot.commands.economy._send_bet_result", new_callable=AsyncMock):
            await self.run_prefix_callback("coinflip", A, 10, "cara")
        self.assertEqual(a.get_profile(USER).balance, 90)
        self.assertEqual(b.get_profile(USER).balance, 100)

        ctx = await self.run_prefix_callback("21", B, 20)
        view = ctx.send.await_args.kwargs["view"]
        wrong = SimpleNamespace(user=member(USER, A), guild_id=A, response=response())
        self.assertFalse(await view.interaction_check(wrong))
        valid = SimpleNamespace(user=member(USER, B), guild_id=B, response=response())
        self.assertTrue(await view.interaction_check(valid))
        view._player_hand = ["10S", "8H"]
        view._dealer_hand = ["10H", "9D"]
        await view.stand.callback(valid)
        self.assertEqual(a.get_profile(USER).balance, 90)
        self.assertEqual(b.get_profile(USER).balance, 80)

    async def test_sync_registers_only_safe_commands_in_both_pilot_guilds(self):
        guilds = [guild(UNKNOWN), guild(MAIN), guild(A), guild(B)]
        with patch.object(type(self.bot), "guilds", guilds), patch.object(self.bot.tree, "sync", AsyncMock(return_value=[])) as sync:
            await _sync_slash_commands(self.bot)
            self.assertEqual([c.kwargs["guild"].id for c in sync.await_args_list], [MAIN, A, B])
        a_cmds = {command.name for command in self.bot.tree.get_commands(guild=guild(A))}
        b_cmds = {command.name for command in self.bot.tree.get_commands(guild=guild(B))}
        self.assertEqual(a_cmds, b_cmds)
        self.assertIn("daily", a_cmds)
        self.assertNotIn("dailyconfig", a_cmds)
        self.assertNotIn("levelglobal", a_cmds)
        self.assertNotIn("perfil", a_cmds)

    def test_dedicated_pilot_starts_without_primary_or_ai_key(self):
        settings = replace(self.settings, primary_guild_id=None, openai_api_key=None)
        self.assertFalse(settings.ai_chat_enabled)
        bot = create_bot(settings)
        self.assertIsNone(bot._select_primary_guild())
        with self.assertRaises(ValueError):
            bot._guild_economies.resolve(MAIN)
        self.assertEqual(bot._guild_economies.resolve(A).get_profile(USER).balance, 0)

    def isolated_settings(self):
        return replace(
            self.settings, environment="production", primary_guild_id=None,
            guild_economy_pilot_ids=frozenset(), isolated_production_guild_id=A,
            isolated_production_application_id=USER, openai_api_key=None,
        )

    async def test_isolated_production_publishes_only_in_new_guild(self):
        bot = create_bot(self.isolated_settings())
        with patch.object(type(bot), "guilds", [guild(MAIN), guild(B), guild(A)]), patch.object(bot.tree, "sync", AsyncMock(return_value=[])) as sync:
            await _sync_slash_commands(bot)
            self.assertEqual([call.kwargs["guild"].id for call in sync.await_args_list], [A])
        for old in (MAIN, B, None):
            with self.assertRaises(ValueError):
                bot._guild_economies.resolve(old)
        self.assertEqual(bot._guild_economies.resolve(A).get_profile(USER).balance, 0)
        iso_interaction = SimpleNamespace(guild_id=MAIN, data={"name": "daily"}, response=response())
        self.assertFalse(await bot.tree.interaction_check(iso_interaction))

    def test_isolated_release_rejects_legacy_config_and_wrong_application(self):
        settings = self.isolated_settings()
        for override in ({"primary_guild_id": MAIN}, {"site_api_enabled": True},
                         {"isolated_production_application_id": None}, {"lavalink_enabled": True},
                         {"guild_economy_pilot_ids": frozenset({B})}):
            with self.subTest(override=override), self.assertRaises(RuntimeError):
                create_bot(replace(settings, **override))
        bot = create_bot(settings)
        bot._connection.user = SimpleNamespace(id=OTHER)
        with self.assertRaisesRegex(RuntimeError, "token"):
            bot._check_isolated_application()
        bot._connection.user = SimpleNamespace(id=USER)
        bot._check_isolated_application()

    def test_production_activation_and_legacy_id_overlap_are_refused(self):
        with self.assertRaises(RuntimeError):
            create_bot(replace(self.settings, environment="production"))
        with self.assertRaises(RuntimeError):
            create_bot(replace(self.settings, primary_guild_id=A))
