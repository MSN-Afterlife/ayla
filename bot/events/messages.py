import asyncio
import logging
import sqlite3

import discord

from discord import Message
from discord.ext import commands

from bot.characters.loader import load_character
from bot.config import Settings
from bot.conversation.discord_gateway import DiscordGateway
from bot.conversation.engine import Decision, Engine, can_consider
from bot.conversation.journal import Journal
from bot.conversation.provider import OpenAIResponses
from bot.memory.conversation_store import ConversationStore
from bot.services.chat_engine import ChatEngine
from bot.services.chat_engine import AsyncOpenAI, ChatEngineError
from bot.services.chat_config import ChatConfigStore
from bot.services.level_service import LevelService


LOG = logging.getLogger(__name__)


def _v2_available(settings: Settings) -> bool:
    return (settings.environment == "staging" and settings.chat_v2_enabled
            and bool(settings.chat_v2_channel_ids) and bool(settings.openai_api_key)
            and AsyncOpenAI is not None)


def _typing_delay(text: str) -> float:
    # Keep short replies conversational and cap long ones well below Discord's typing expiry.
    return min(4.5, 1.25 + len(text.strip()) / 42)


async def _pilot_reply(message: Message, text: str, lock: asyncio.Lock) -> None:
    async with lock:
        try:
            async with message.channel.typing():
                await asyncio.sleep(_typing_delay(text))
        except discord.HTTPException as error:
            LOG.debug("chat_v2 typing unavailable status=%s", error.status)
        await message.reply(text, allowed_mentions=discord.AllowedMentions.none(), mention_author=False)


def setup_message_events(bot: commands.Bot, settings: Settings, chat_config: ChatConfigStore) -> None:
    character = load_character(settings.character_file)
    memory = ConversationStore(limit=settings.memory_limit)
    chat_engine = ChatEngine(character, settings)
    level_service = LevelService(settings)
    gateway = DiscordGateway()
    pilot = Engine(OpenAIResponses(AsyncOpenAI(api_key=settings.openai_api_key, max_retries=0),
                                   settings.chat_v2_model or settings.openai_model),
                   history_limit=settings.memory_limit) if _v2_available(settings) else None
    journal = None
    if pilot is not None and settings.chat_v2_journal_path:
        try:
            journal = Journal(settings.chat_v2_journal_path)
        except (OSError, sqlite3.Error) as error:
            LOG.error("chat_v2 journal_init_failed error_class=%s", type(error).__name__)
    typing_locks = {channel_id: asyncio.Lock() for channel_id in settings.chat_v2_channel_ids} if pilot else {}

    @bot.event
    async def on_message(message: Message) -> None:
        if message.author.bot:
            return

        await bot.process_commands(message)

        uno_reaction = getattr(bot, "_handle_uno_reaction", None)
        if uno_reaction and await uno_reaction(message):
            return

        if _is_command_message(message.content, bot.command_prefix):
            return

        if message.guild:
            level_service.add_message_xp(
                guild_id=message.guild.id,
                user_id=message.author.id,
                user_name=message.author.display_name,
            )

        if pilot is not None and message.guild and message.channel.id in settings.chat_v2_channel_ids:
            content = _clean_bot_mention(message.clean_content, bot.user.display_name if bot.user else "")
            turn = gateway.turn(message, bot.user, content)
            addressed = can_consider(turn)
            technical_error = False
            try:
                decision = await pilot.respond(message.channel.id, turn)
            except Exception as error:
                LOG.warning("chat_v2 fallback error_class=%s", type(error).__name__)
                if not addressed:
                    return
                technical_error = True
                decision = Decision("reply", "ih, travei aqui. tenta de novo daqui a pouco?")
            if addressed and decision.action == "ignore":
                decision = Decision("reply", "tô aqui. só fiquei sem resposta agora.")
            outcome = "technical_error" if technical_error else decision.action
            try:
                if decision.action == "reply":
                    await _pilot_reply(message, decision.text, typing_locks[message.channel.id])
                elif decision.action == "react":
                    await message.add_reaction(decision.emoji)
            except discord.HTTPException:
                outcome = "delivery_error"
                raise
            finally:
                if addressed and journal is not None:
                    try:
                        await journal.record(
                            channel_id=message.channel.id, message_id=message.id,
                            speaker=turn.speaker, input_text=content, attachment_count=turn.attachments,
                            outcome=outcome, output_text=decision.text or decision.emoji or None,
                            received_at=message.created_at,
                        )
                    except (OSError, sqlite3.Error) as error:
                        LOG.error("chat_v2 journal_write_failed error_class=%s", type(error).__name__)
            return

        configured_channel_id = chat_config.get_channel_id(message.guild.id) if message.guild else None
        if configured_channel_id and message.channel.id != configured_channel_id:
            return

        mentioned = bool(bot.user and bot.user in message.mentions)
        if not configured_channel_id and not mentioned:
            return

        conversation_id = f"{message.guild.id if message.guild else 'dm'}:{message.channel.id}"
        user_name = message.author.display_name
        content = _clean_bot_mention(message.clean_content, bot.user.display_name if bot.user else "")
        history = memory.get_recent(conversation_id)
        try:
            response = await chat_engine.reply(history, user_name, content)
        except ChatEngineError as error:
            await message.channel.send(str(error))
            return

        memory.add(conversation_id, user_name, content)
        memory.add(conversation_id, character.name, response)

        await message.channel.send(response)


def _is_command_message(content: str, prefixes) -> bool:
    if isinstance(prefixes, str):
        return content.startswith(prefixes)

    return any(content.startswith(prefix) for prefix in prefixes)


def _clean_bot_mention(content: str, bot_name: str) -> str:
    if not bot_name:
        return content.strip()

    return content.replace(f"@{bot_name}", "").strip()
