"""Typed contracts shared by the conversational pipeline and adapters."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol


@dataclass(frozen=True)
class Turn:
    speaker: str  # Stable pseudonym derived from the Discord ID within the channel.
    text: str
    reply_to: str | None = None
    directed: bool = False
    others_reply: bool = False
    attachments: int = 0
    assistant: bool = False


@dataclass(frozen=True)
class Decision:
    action: Literal["reply", "react", "ignore"]
    text: str = ""
    emoji: str = ""


class Generator(Protocol):
    async def generate(self, messages: list[dict[str, str]]) -> Decision: ...
