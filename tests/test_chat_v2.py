import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import discord

from bot.config import Settings
from bot.conversation.engine import Decision, Engine, Turn, can_consider
from bot.conversation.provider import OpenAIResponses
from bot.events.messages import _typing_delay, _v2_available, setup_message_events
from evals.chatbot import load_cases


class PolicyTests(TestCase):
    def test_hand_authored_fixtures(self):
        cases = load_cases()
        self.assertEqual(len(cases), 100)
        self.assertEqual(len({row[4] for row in cases}), 100)
        self.assertGreaterEqual(min(Counter(row[1] for row in cases).values()), 10)
        for key, _, action, event, text, _ in cases:
            with self.subTest(key=key):
                t = Turn("p1", text, directed=event in {"mention", "reply_to_bot"},
                         others_reply=event == "third_party_reply")
                self.assertEqual(can_consider(t), action != "ignore")

    def test_typing_delay_increases_with_text_and_has_a_cap(self):
        self.assertGreaterEqual(_typing_delay("oi"), 1.25)
        self.assertGreater(_typing_delay("uma ideia e mais um pouco"), _typing_delay("oi"))
        self.assertEqual(_typing_delay("a" * 420), 4.5)

    def test_prod_always_disabled(self):
        s = Settings(discord_token="fixture", chat_v2_enabled=True,
                     chat_v2_channel_ids=frozenset({12}), openai_api_key="fixture")
        self.assertFalse(_v2_available(s))
        self.assertTrue(_v2_available(replace(s, environment="staging")))
        self.assertFalse(_v2_available(replace(s, environment="staging", chat_v2_channel_ids=frozenset())))


class EngineTests(IsolatedAsyncioTestCase):
    async def test_ignores_ambient_but_keeps_local_context_and_roles(self):
        generator = SimpleNamespace(generate=AsyncMock(return_value=Decision("reply", "lagou, né?")))
        engine = Engine(generator)
        self.assertEqual(await engine.respond(1, Turn("p2", "caiu o server", others_reply=True)),
                         Decision("ignore"))
        generator.generate.assert_not_awaited()
        await engine.respond(1, Turn("p1", "voltou?", directed=True))
        await engine.respond(1, Turn("p1", "e agora?", directed=True))
        first = generator.generate.await_args_list[0].args[0]
        self.assertEqual([m["role"] for m in first], ["developer", "user", "user"])
        self.assertEqual(json.loads(first[1]["content"])["texto"], "caiu o server")
        last = generator.generate.await_args.args[0]
        self.assertIn("assistant", [m["role"] for m in last])
        await engine.respond(2, Turn("p1", "oi", directed=True))
        self.assertNotIn("caiu o server", str(generator.generate.await_args.args))

    async def test_sanitizes_mentions_and_uses_a_bounded_regeneration(self):
        repeats = Decision("reply", "Ayla: <@123> @everyone eu juro que a ponte saiu voando")
        generator = SimpleNamespace(generate=AsyncMock(side_effect=[
            repeats, repeats, Decision("reply", "foi quase um lançamento espacial"),
        ]))
        e = Engine(generator)
        t = Turn("p1", "e a ponte?", directed=True)
        self.assertEqual((await e.respond(1, t)).text, "eu juro que a ponte saiu voando")
        self.assertEqual((await e.respond(1, t)).text, "foi quase um lançamento espacial")
        self.assertEqual(generator.generate.await_count, 3)

    async def test_pilot_limits_casual_replies_and_keeps_brevity_per_speaker(self):
        generator = SimpleNamespace(generate=AsyncMock(
            return_value=Decision("reply", "uma frase relativamente longa " * 10)))
        e = Engine(generator)
        for speaker, text, limit in [
            ("p1", "oi", 120), ("p1", "muito texto fala menos", 72),
            ("p1", "tudo bem e você?", 72), ("p2", "oi", 120),
            ("p1", "explica passo a passo", 420),
        ]:
            with self.subTest(text=text):
                result = await e.respond(1, Turn(speaker, text, directed=True))
                self.assertLessEqual(len(result.text), limit)
                args = generator.generate.await_args.args[0]
                self.assertEqual(json.loads(args[-1]["content"])["limite_caracteres"], limit)
        self.assertLessEqual(generator.generate.await_count, 10)

    async def test_roleplay_requires_own_invitation_and_stops_without_model(self):
        generator = SimpleNamespace(generate=AsyncMock(return_value=Decision("reply", "ah pronto")))
        e = Engine(generator)

        async def check(speaker, text, allowed, channel=1):
            await e.respond(channel, Turn(speaker, text, directed=True))
            args = generator.generate.await_args.args[0]
            self.assertEqual(json.loads(args[-1]["content"])["zoeira_liberada"], allowed)

        await check("p1", "porra, morri", False)
        await check("p1", "pode me zoar, morri pro tutorial", True)
        await check("p2", "zoa meu amigo", False)
        await check("p1", "olha isso", False, channel=2)
        await check("p1", "de novo", True)
        before = generator.generate.await_count
        self.assertEqual(await e.respond(1, Turn("p1", "para de me zoar", directed=True)),
                         Decision("reply", "foi mal, parei"))
        self.assertEqual(await e.respond(1, Turn("p1", "não me responde", directed=True)),
                         Decision("reply", "beleza, paro por aqui."))
        self.assertEqual(generator.generate.await_count, before)
        await check("p1", "tava ruim mesmo?", False)

    async def test_timeout_clears_channel_lock(self):
        async def delayed(*_):
            await asyncio.sleep(.1)
        generator = SimpleNamespace(generate=AsyncMock(side_effect=delayed))
        e = Engine(generator, timeout=.005)
        t = Turn("p", "oi", directed=True)
        with self.assertRaises(TimeoutError):
            await e.respond(1, t)
        generator.generate.side_effect = None
        generator.generate.return_value = Decision("react", emoji="💙")
        self.assertEqual((await e.respond(1, t)).action, "react")

    async def test_provider_stateless_json_schema(self):
        reply = SimpleNamespace(status="completed", output_text='{"action":"reply","text":"suave","emoji":""}')
        client = SimpleNamespace(responses=SimpleNamespace(create=AsyncMock(return_value=reply)))
        self.assertEqual(await OpenAIResponses(client, "fixture").generate([]), Decision("reply", "suave"))
        kwargs = client.responses.create.await_args.kwargs
        self.assertFalse(kwargs["store"])
        self.assertTrue(kwargs["text"]["format"]["strict"])
        self.assertLessEqual(kwargs["max_output_tokens"], 300)

    async def test_provider_refusal_and_schema_without_silence(self):
        part = SimpleNamespace(type="refusal")
        reply = SimpleNamespace(status="completed", output_text="", output=[SimpleNamespace(content=[part])])
        client = SimpleNamespace(responses=SimpleNamespace(create=AsyncMock(return_value=reply)))
        self.assertEqual(await OpenAIResponses(client, "fixture").generate([]),
                         Decision("reply", "com isso eu não posso ajudar."))
        schema = client.responses.create.await_args.kwargs["text"]["format"]["schema"]
        self.assertEqual(schema["properties"]["action"]["enum"], ["reply", "react"])

    async def test_a_name_only_mention_answers_without_model(self):
        generator = SimpleNamespace(generate=AsyncMock())
        decision = await Engine(generator).respond(1, Turn("p", "", directed=True))
        self.assertEqual(decision, Decision("reply", "oi, chamou?"))
        generator.generate.assert_not_awaited()

    async def test_discord_entrypoint_preserves_commands_uno_xp_and_routes_only_pilot(self):
        user = SimpleNamespace(id=9, display_name="Ayla")
        bot = SimpleNamespace(user=user, command_prefix="a!", process_commands=AsyncMock(),
                              event=lambda f: f, _handle_uno_reaction=AsyncMock(return_value=False))
        chat_config = SimpleNamespace(get_channel_id=Mock(return_value=21))
        message = SimpleNamespace(author=SimpleNamespace(id=1, bot=False, display_name="Pessoa"),
                                  guild=SimpleNamespace(id=4), channel=SimpleNamespace(id=21, send=AsyncMock(), typing=MagicMock()),
                                  mentions=[user], content="@Ayla oi", clean_content="@Ayla oi",
                                  reference=None, attachments=[], reply=AsyncMock(), add_reaction=AsyncMock())
        pilot = Mock()
        pilot.respond = AsyncMock(return_value=Decision("reply", "opa"))
        s = Settings(discord_token="fixture", openai_api_key="fixture", environment="staging",
                     chat_v2_enabled=True, chat_v2_channel_ids=frozenset({21}))
        with patch("bot.events.messages.ChatEngine") as old, patch("bot.events.messages.AsyncOpenAI"), \
             patch("bot.events.messages.LevelService") as levels, patch("bot.events.messages.Engine", return_value=pilot), \
             patch.object(bot, "event", side_effect=lambda f: setattr(bot, f.__name__, f)), \
             patch("bot.events.messages.asyncio.sleep", new_callable=AsyncMock) as sleep:
            setup_message_events(bot, s, chat_config)
            await bot.on_message(message)
            bot.process_commands.assert_awaited_once_with(message)
            bot._handle_uno_reaction.assert_awaited_once_with(message)
            levels.return_value.add_message_xp.assert_called_once()
            old.return_value.reply.assert_not_called()
            self.assertEqual(message.reply.await_args.args, ("opa",))
            self.assertFalse(message.reply.await_args.kwargs["mention_author"])
            self.assertEqual(message.reply.await_args.kwargs["allowed_mentions"].to_dict(), discord.AllowedMentions.none().to_dict())
            self.assertNotEqual(pilot.respond.await_args.args[1].speaker, "Pessoa")
            message.channel.typing.assert_called_once_with()
            sleep.assert_awaited_once_with(_typing_delay("opa"))
            message.channel.typing.reset_mock()
            sleep.reset_mock()
            pilot.respond.return_value = Decision("react", emoji="💀")
            await bot.on_message(message)
            message.add_reaction.assert_awaited_once_with("💀")
            pilot.respond.return_value = Decision("ignore")
            await bot.on_message(message)
            self.assertEqual(message.reply.await_args.args, ("tô aqui. só fiquei sem resposta agora.",))
            self.assertEqual(message.reply.await_count, 2)
            pilot.respond.side_effect = TimeoutError()
            await bot.on_message(message)
            self.assertEqual(message.reply.await_args.args, ("ih, travei aqui. tenta de novo daqui a pouco?",))
            old.return_value.reply.assert_not_called()


    async def test_discord_journal_records_directed_turn_only(self):
        user = SimpleNamespace(id=9, display_name="Ayla")
        bot = SimpleNamespace(user=user, command_prefix="a!", process_commands=AsyncMock())
        chat_config = SimpleNamespace(get_channel_id=Mock(return_value=None))
        message = SimpleNamespace(id=10, created_at=datetime.now(timezone.utc),
                                  author=SimpleNamespace(id=1, bot=False, display_name="Pessoa"),
                                  guild=SimpleNamespace(id=4), channel=SimpleNamespace(id=21, typing=MagicMock()),
                                  mentions=[], content="mensagem ambiente", clean_content="mensagem ambiente",
                                  reference=None, attachments=[], reply=AsyncMock(), add_reaction=AsyncMock())
        pilot = SimpleNamespace(respond=AsyncMock(side_effect=[Decision("ignore"), Decision("reply", "opa")]))
        bot.event = lambda f: setattr(bot, f.__name__, f)
        with TemporaryDirectory() as tmp, patch("bot.events.messages.ChatEngine"), \
             patch("bot.events.messages.AsyncOpenAI"), patch("bot.events.messages.LevelService"), \
             patch("bot.events.messages.Engine", return_value=pilot), \
             patch("bot.events.messages.asyncio.sleep", new_callable=AsyncMock):
            db = Path(tmp) / "journal.sqlite3"
            settings = Settings(discord_token="fixture", openai_api_key="fixture", environment="staging",
                                chat_v2_enabled=True, chat_v2_channel_ids=frozenset({21}),
                                chat_v2_journal_path=str(db))
            setup_message_events(bot, settings, chat_config)
            await bot.on_message(message)
            message.id = 11
            message.mentions = [user]
            message.content = message.clean_content = "@Ayla oi"
            await bot.on_message(message)
            with closing(sqlite3.connect(db)) as con:
                self.assertEqual(con.execute(
                    "SELECT message_id, input_text, outcome, output_text FROM conversation_interactions"
                ).fetchall(), [("11", "oi", "reply", "opa")])
                self.assertEqual(con.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            settings = replace(settings, environment="prod", chat_v2_journal_path=str(Path(tmp) / "no-prod.sqlite3"))
            setup_message_events(bot, settings, chat_config)
            self.assertFalse(Path(settings.chat_v2_journal_path).exists())
