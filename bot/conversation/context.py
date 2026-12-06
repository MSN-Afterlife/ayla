"""Serialize untrusted Discord context without promoting it to instructions."""
from __future__ import annotations

import json

from bot.conversation.models import Turn


def input_payload(turn: Turn, style: tuple[int, bool] | None = None) -> str:
    return json.dumps({"participante": turn.speaker, "texto": turn.text[:1200],
                       "responde_a": turn.reply_to, "dirigida_a_ayla": turn.directed,
                       "anexos_nao_lidos": min(10, max(0, turn.attachments)),
                       **({"limite_caracteres": style[0], "zoeira_liberada": style[1]} if style else {})},
                      ensure_ascii=False)
