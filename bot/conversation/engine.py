"""Opt-in conversational pilot: no business actions and no external data retrieval."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from itertools import islice

from bot.conversation.context import input_payload
from bot.conversation.dialogue import preference, style_limits, can_consider
from bot.conversation.models import Decision, Generator, Turn
from bot.conversation.persona import (
    ground_continuity_reply, habit_reply, invented_experience_in_support, listening_reply,
    persona_context, private_profile_request,
)
from bot.conversation.rendering import REACTIONS, fit_reply, normalize_decision, is_repetitive

__all__ = ["Decision", "Engine", "Generator", "REACTIONS", "Turn", "can_consider", "input_payload"]

LOG = logging.getLogger(__name__)


class Engine:
    def __init__(self, generator: Generator, *, history_limit: int = 12, max_channels: int = 32,
                 timeout: float = 12, ttl: float = 1800):
        self.generator = generator
        self.history_limit = min(24, max(2, history_limit))
        self.max_channels = max(1, max_channels)
        self.timeout = timeout
        self.ttl = ttl
        self._history: dict[int, tuple[float, deque[Turn]]] = {}
        self._busy: set[int] = set()
        self._capacity = asyncio.Semaphore(4)

    def _buffer(self, channel: int) -> deque[Turn] | None:
        now = time.monotonic()
        for key, (last, _) in list(self._history.items()):
            if key not in self._busy and now - last > self.ttl:
                del self._history[key]
        if channel not in self._history:
            if len(self._history) >= self.max_channels:
                idle = [(last, key) for key, (last, _) in self._history.items() if key not in self._busy]
                if not idle:
                    return None
                del self._history[min(idle)[1]]
            self._history[channel] = now, deque(maxlen=self.history_limit)
        _, history = self._history[channel]
        self._history[channel] = now, history
        return history

    async def respond(self, channel: int, turn: Turn) -> Decision:
        if channel in self._busy:
            return (Decision("reply", "tô respondendo outra coisa agora.")
                    if can_consider(turn) else Decision("ignore"))
        history = self._buffer(channel)
        if history is None:
            return (Decision("reply", "tô com coisa demais aberta agora.")
                    if can_consider(turn) else Decision("ignore"))
        if not can_consider(turn):
            if turn.text:
                history.append(turn)
            return Decision("ignore")
        requested = preference(turn)
        if requested in {"stop", "silent"}:
            history.append(turn)
            decision = Decision("reply", "beleza, paro por aqui." if requested == "silent" else "foi mal, parei")
            history.append(Turn("ayla", decision.text, assistant=True))
            return decision
        snapshot = list(islice(reversed(history), 10))[::-1]
        if turn.directed and not turn.text.strip():
            grounded_reply = "não consigo abrir o anexo daqui." if turn.attachments else "oi, chamou?"
        elif private_profile_request(turn.text):
            grounded_reply = "não vou tirar diagnóstico de ninguém pelo chat."
        else:
            grounded_reply = listening_reply(turn.text) or habit_reply(turn, snapshot)
        if grounded_reply is not None:
            history.append(turn)
            history.append(Turn("ayla", grounded_reply, assistant=True))
            return Decision("reply", grounded_reply)
        self._busy.add(channel)
        limit, banter = style_limits(turn, snapshot)
        messages = [{"role": "developer", "content": persona_context(turn.text, banter=banter)}]
        messages.extend({"role": "assistant" if t.assistant else "user",
                         "content": t.text[:1200] if t.assistant else input_payload(t)}
                        for t in snapshot)
        messages.append({"role": "user", "content": input_payload(turn, (limit, banter))})
        started = time.monotonic()
        try:
            async with asyncio.timeout(self.timeout):
                async with self._capacity:
                    decision = normalize_decision(await self.generator.generate(messages), turn)
                    if decision.action == "reply" and (
                        len(decision.text) > limit or is_repetitive(decision.text, snapshot)
                    ):
                        try:
                            async with asyncio.timeout(min(2.5, self.timeout / 3)):
                                alternative = normalize_decision(await self.generator.generate([
                                    messages[0], {"role": "developer", "content":
                                                  f"Reescreva em até {limit} caracteres, sem repetir "
                                                  "frase anterior. Preserve a ideia e a voz da Ayla."},
                                    *messages[1:]]), turn)
                            if alternative.action == "reply" and len(alternative.text) <= max(limit, len(decision.text)):
                                decision = alternative
                        except Exception:
                            LOG.info("chat_v2 reformulation_skipped")
                    if decision.action == "reply":
                        reply = ground_continuity_reply(turn, snapshot, decision.text)
                        if invented_experience_in_support(turn.text, reply):
                            reply = "pô, dá pra entender por que isso pesou. pode desabafar."
                        decision = Decision("reply", fit_reply(reply, limit))
            history.append(turn)
            if decision.action == "reply":
                history.append(Turn("ayla", decision.text, assistant=True))
            LOG.info("chat_v2 action=%s elapsed_ms=%d", decision.action, (time.monotonic() - started) * 1000)
            return decision
        finally:
            self._busy.remove(channel)
