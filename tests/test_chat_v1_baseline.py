import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bot.characters.loader import load_character
from bot.config import Settings
from bot.memory.conversation_store import ConversationStore, MessageEntry
from bot.services.chat_engine import ChatEngine


class V1Baseline(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_and_provider_contract(self):
        completed = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Lyn: saquei"))])
        create = AsyncMock(return_value=completed)
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        with patch("bot.services.chat_engine.AsyncOpenAI", return_value=client):
            engine = ChatEngine(load_character("bot/characters/default.json"),
                                Settings(discord_token="fixture", openai_api_key="fixture"))
        result = await engine.reply([MessageEntry("Bia", "estou em marte")], "Lia", "e agora?")
        self.assertEqual(result, "saquei")
        args = create.await_args.kwargs
        self.assertEqual([m["role"] for m in args["messages"]], ["user"])
        for marker in ("Bia: estou em marte", "Mensagem atual de Lia: e agora?"):
            self.assertIn(marker, args["messages"][0]["content"])
        self.assertEqual((args["max_tokens"], args["temperature"]), (220, 1.05))

    def test_memory_window_partition_and_restart(self):
        store = ConversationStore(limit=2)
        for i in range(3):
            store.add("guild-a:channel-a", "Bia", str(i))
        self.assertEqual([m.content for m in store.get_recent("guild-a:channel-a")], ["1", "2"])
        self.assertEqual(store.get_recent("guild-b:channel-a"), [])
        self.assertEqual(ConversationStore(limit=2).get_recent("guild-a:channel-a"), [])
