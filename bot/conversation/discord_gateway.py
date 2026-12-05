from __future__ import annotations

import hashlib
import hmac
import secrets

import discord

from bot.conversation.engine import Turn


class DiscordGateway:
    def __init__(self) -> None:
        self._key = secrets.token_bytes(32)

    def _participant(self, channel: int, author: int) -> str:
        value = hmac.new(self._key, f"{channel}:{author}".encode(), hashlib.sha256)
        return "p_" + value.hexdigest()[:12]

    def turn(self, message: discord.Message, bot_user, cleaned: str) -> Turn:
        channel = message.channel.id
        reference = message.reference
        replied = getattr(reference, "resolved", None)
        same_channel = isinstance(replied, discord.Message) and replied.channel.id == channel
        target = replied.author.id if same_channel else None
        bot_id = bot_user.id if bot_user else None
        mentions_bot = any(user.id == bot_id for user in message.mentions)
        replying_to_bot = target is not None and target == bot_id
        return Turn(
            speaker=self._participant(channel, message.author.id), text=cleaned[:1200],
            reply_to=("ayla" if replying_to_bot else self._participant(channel, target)) if target else None,
            directed=mentions_bot or replying_to_bot,
            others_reply=reference is not None and not replying_to_bot,
            attachments=len(message.attachments),
        )
