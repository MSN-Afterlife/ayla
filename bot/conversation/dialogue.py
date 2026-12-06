"""Addressing, participant preferences and turn-level interaction limits."""
from __future__ import annotations

import re
import unicodedata

from bot.conversation.models import Turn


def can_consider(turn: Turn) -> bool:
    if turn.directed:
        return bool(turn.text.strip() or turn.attachments)
    if turn.others_reply:
        return False
    return bool(re.match(r"^ayla(?:[\s,:!?]|$)", turn.text.strip(), re.I))


def _intent(text: str) -> str:
    text = re.sub(r"^ayla\b[\s,:!?]*", "", text.strip(), flags=re.I)
    text = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in text if not unicodedata.combining(c))


def preference(turn: Turn) -> str:
    text = _intent(turn.text)
    if re.fullmatch(r"(?:por favor[ ,]+)?(?:nao (?:me )?respond[ae]|(?:pode )?ficar em silencio|pare? de me responder)[.! ]*", text):
        return "silent"
    if re.match(r"^(?:(?:ja deu|sem zoeira)[.! ]*$|(?:para|pare|chega)(?:\s+(?:com (?:a |essa )?zoeira|de (?:me )?(?:zoar|provocar)|de brincadeira)|[.! ]*$))", text):
        return "stop"
    if re.search(r"\b(?:fala (?:bem )?menos|sem textao|(?:seja|responde?) (?:mais )?curt[ao]|resum(?:e|a) (?:isso|ai))\b", text):
        return "short"
    if re.match(r"^(?:explica|detalha|desenvolve|pode explicar|quero detalhes|passo a passo)\b", text):
        return "detail"
    if re.match(r"^(?:pode me zoar|me zoa|me zoe|manda um roast|faz um roast de mim|pode tirar sarro de mim)\b", text):
        return "banter"
    return ""


def style_limits(turn: Turn, past: list[Turn]) -> tuple[int, bool]:
    own = [preference(old) for old in reversed(past)
           if old.speaker == turn.speaker and not old.assistant and can_consider(old)]
    prefs = [preference(turn), *own]
    brevity = next((p for p in prefs if p in {"short", "detail"}), "")
    banter = next((p for p in prefs if p in {"banter", "stop", "silent"}), "") == "banter"
    technical = re.match(r"^(?:como (?:eu )?(?:configur|instal|corrig|verific|resolv)|qual a diferenca|mostra o passo a passo)", _intent(turn.text))
    limit = 420 if brevity == "detail" or (technical and brevity != "short") else 72 if brevity == "short" else 120
    return limit, banter
