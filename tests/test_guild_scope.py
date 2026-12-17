import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from bot.client import create_bot
from bot.config import Settings, _load_primary_guild_id
from bot.services.site_api import SiteApiServer


TARGET_ID = 123456789012345678
OTHER_ID = 223456789012345678


def guild(guild_id, *, unavailable=False):
    return SimpleNamespace(id=guild_id, name="MSN Afterlife", unavailable=unavailable)


class GuildScopeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.settings = Settings(
            discord_token="test-token", primary_guild_id=TARGET_ID,
            site_api_enabled=False, lavalink_enabled=False,
            lastfm_enabled=False, site_admin_api_key="test-admin",
            levels_database_path=str(root / "levels.sqlite3"),
            chat_config_path=str(root / "chat_config.json"),
            presence_config_path=str(root / "presence_config.json"),
            uno_monsters_path=str(root / "monsters.json"),
            lastfm_database_path=str(root / "lastfm.sqlite3"),
            economy_write_gate_state_path=str(root / "economy-gate.json"),
            moderation_database_path=str(root / "moderation.sqlite3"),
        )

    def make_bot(self, primary_id=TARGET_ID):
        return create_bot(replace(self.settings, primary_guild_id=primary_id))

    def test_only_exact_id_selects_even_when_two_names_match(self):
        bot = self.make_bot()
        other, target = guild(OTHER_ID), guild(TARGET_ID)
        # Wrong same-name guild is listed first; get_guild resolves by ID.
        with patch.object(type(bot), "guilds", [other, target]), patch.object(bot, "get_guild", return_value=target) as lookup:
            self.assertIs(bot._select_primary_guild(), target)
            lookup.assert_called_once_with(TARGET_ID)

    def test_no_primary_selection_for_missing_wrong_or_unavailable_id(self):
        for primary, result in [(None, None), (TARGET_ID, None), (TARGET_ID, guild(OTHER_ID)), (TARGET_ID, guild(TARGET_ID, unavailable=True))]:
            with self.subTest(primary=primary, result=result):
                bot = self.make_bot(primary)
                with patch.object(type(bot), "guilds", [guild(OTHER_ID)]), patch.object(bot, "get_guild", return_value=result):
                    self.assertIsNone(bot._select_primary_guild())
                    self.assertIsNone(bot._seasonal_guild())
                    self.assertIsNone(bot._bot_site_info()["guildId"])

    async def test_moderation_stats_never_aggregate_on_missing_or_wrong_id(self):
        service = Mock()
        service.get_stats.return_value = {"counts": {}, "lastCaseId": None}
        req = SimpleNamespace(headers={"Authorization": "Bearer test-admin"})
        for guild_id, status in [(None, 503), (OTHER_ID, 503), (TARGET_ID, 200)]:
            with self.subTest(guild_id=guild_id):
                service.reset_mock()
                api = SiteApiServer(self.settings, lambda: True, moderation_service=service,
                                    bot_info_provider=lambda: {"guildId": guild_id})
                result = await api._moderation_stats(req)
                self.assertEqual(result.status, status)
                if status == 200:
                    service.get_stats.assert_called_once_with(guild_id=TARGET_ID)
                else:
                    service.get_stats.assert_not_called()

    def test_explicit_bad_setting_never_uses_legacy_id(self):
        with patch.dict("os.environ", {"PRIMARY_GUILD_ID": "MSN Afterlife", "DISCORD_GUILD_ID": str(TARGET_ID)}, clear=True):
            self.assertIsNone(_load_primary_guild_id())
        with patch.dict("os.environ", {"DISCORD_GUILD_ID": str(TARGET_ID)}, clear=True):
            self.assertEqual(_load_primary_guild_id(), TARGET_ID)
        with patch.dict("os.environ", {"PRIMARY_GUILD_ID": str(OTHER_ID), "DISCORD_GUILD_ID": str(TARGET_ID)}, clear=True):
            self.assertEqual(_load_primary_guild_id(), OTHER_ID)
