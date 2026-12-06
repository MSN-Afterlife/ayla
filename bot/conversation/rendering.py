"""Normalize model output and keep retry/length decisions bounded."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter

from bot.conversation.models import Decision, Turn

REACTIONS = {"😂", "💙", "👀", "🙌", "😔", "✅", "✨", "💀"}


def fit_reply(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    prefix = text[:limit]
    sentences = re.split(r"(?<=[.!?])\s+|\n+", prefix)
    if len(sentences) > 1 and sentences[0].strip():
        return sentences[0].strip()
    prefix = text[:limit - 1]
    if " " in prefix:
        prefix = prefix.rsplit(" ", 1)[0]
    return prefix.rstrip(" ,;:-") + "…"


def _tokens(text: str) -> Counter:
    text = unicodedata.normalize("NFKC", text).casefold()
    return Counter(re.findall(r"\w+", text))


def is_repetitive(text: str, history: list[Turn]) -> bool:
    words = _tokens(text)
    # Do not penalize normal short acknowledgments.
    if sum(words.values()) < 6:
        return False
    for item in history:
        if not item.assistant:
            continue
        old = _tokens(item.text)
        total = sum((old | words).values())
        if total and sum((old & words).values()) / total >= .85:
            return True
    return False


def normalize_decision(d: Decision, t: Turn) -> Decision:
    if d.action == "reply":
        clean = re.sub(r"^(?:Ayla|Lyn)\s*:\s*", "", d.text.strip(), flags=re.I)
        clean = re.sub(r"<@(?:[!&])?\d+>|@(everyone|here)\b", "", clean).strip()
        if clean:
            return Decision("reply", text=clean[:1400])
    if d.action == "react" and d.emoji in REACTIONS and not t.text.rstrip().endswith("?"):
        return Decision("react", emoji=d.emoji)
    if not t.directed and d.action == "ignore":
        return Decision("ignore")
    return Decision("reply", "não peguei o que você quis dizer. tenta de outro jeito?") if t.directed else Decision("ignore")
