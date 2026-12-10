import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bot.config import Settings, _load_ignored_message_user_ids, validate_runtime_settings
from bot.events.messages import setup_message_events


class ProductionSettingsTests(unittest.TestCase):
    def test_prod_chat_disabled_but_staging_chat_available(self):
        for environment in ("prod", "production", "staging"):
            with self.subTest(environment=environment):
                self.assertEqual(
                    Settings(discord_token="test", environment=environment).ai_chat_enabled,
                    environment == "staging",
                )

    def test_filter_parser(self):
        with patch.dict(os.environ, {"AYLA_IGNORED_MESSAGE_USER_IDS": "123, 456, 123"}):
            self.assertEqual(_load_ignored_message_user_ids(), frozenset({123, 456}))
        for invalid in ("123,", "0", "-12", "123,nope", str(2**64)):
            with self.subTest(invalid=invalid), patch.dict(
                os.environ, {"AYLA_IGNORED_MESSAGE_USER_IDS": invalid}
            ):
                with self.assertRaisesRegex(RuntimeError, "AYLA_IGNORED_MESSAGE_USER_IDS"):
                    _load_ignored_message_user_ids()

    def test_deployed_production_requires_filter_without_requiring_it_in_staging(self):
        with patch.dict(os.environ, {"AYLA_REQUIRE_IGNORED_USERS": "true"}):
            with self.assertRaisesRegex(RuntimeError, "AYLA_IGNORED_MESSAGE_USER_IDS"):
                validate_runtime_settings(Settings(discord_token="test", site_api_enabled=False))
            validate_runtime_settings(Settings(
                discord_token="test", site_api_enabled=False,
                ignored_message_user_ids=frozenset({123}),
            ))
            validate_runtime_settings(Settings(
                discord_token="test", site_api_enabled=False, environment="staging",
            ))


class ProductionMessagesTests(unittest.IsolatedAsyncioTestCase):
    async def test_filter_precedes_prefix_commands_and_xp_and_does_not_reply(self):
        registered = {}
        bot = SimpleNamespace(
            event=lambda handler: registered.setdefault(handler.__name__, handler),
            process_commands=AsyncMock(),
            command_prefix="a!",
        )
        settings = Settings(discord_token="test", ignored_message_user_ids=frozenset({123}))
        channel = SimpleNamespace(send=AsyncMock())
        with patch("bot.events.messages.LevelService") as levels, patch(
            "bot.events.messages.ChatEngine"
        ) as engine:
            setup_message_events(bot, settings, None)
            message = SimpleNamespace(
                author=SimpleNamespace(id=123, bot=False, display_name="member"),
                content="a!help", guild=None, channel=channel,
            )
            await registered["on_message"](message)
            bot.process_commands.assert_not_awaited()
            levels.return_value.add_message_xp.assert_not_called()
            message.author.id = 456
            await registered["on_message"](message)
            bot.process_commands.assert_awaited_once_with(message)
            engine.assert_not_called()
            channel.send.assert_not_awaited()
