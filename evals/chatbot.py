"""Synthetic A/B runner. No Discord token, no user content, no calls unless --live."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import statistics
import time

from bot.characters.loader import load_character
from bot.config import Settings
from bot.conversation.engine import Engine, Turn, can_consider
from bot.conversation.provider import OpenAIResponses
from bot.memory.conversation_store import MessageEntry
from bot.services.chat_engine import ChatEngine


def load_cases():
    path = Path(__file__).with_name("scenarios.psv")
    lines = (line for line in path.read_text().splitlines() if line and not line.startswith("#"))
    return [(f"{i:03d}", *line.split("|")) for i, line in enumerate(lines, 1)]


async def run(args):
    cases = [c for c in load_cases() if not args.group or c[1] == args.group][:args.limit]
    result = []
    if args.live:
        from openai import AsyncOpenAI
        key = os.environ["OPENAI_API_KEY"]
        client = AsyncOpenAI(api_key=key, max_retries=0, timeout=12)
        settings = Settings(discord_token="fixture", openai_api_key=key, openai_model=args.v1_model)
        v1 = ChatEngine(load_character("bot/characters/default.json"), settings)
        v2 = Engine(OpenAIResponses(client, args.v2_model))
    for i, (case, group, want, event, text, previous) in enumerate(cases, 1):
        t = Turn("p1", text, reply_to="ayla" if event == "reply_to_bot" else None,
                 directed=event in {"mention", "reply_to_bot"}, others_reply=event == "third_party_reply")
        v1_gate = True  # Baseline in its configured channel, fixed in this dataset.
        v2_gate = can_consider(t)
        row = {"case": case, "group": group, "target": want, "v1_gate": v1_gate, "v2_gate": v2_gate}
        if args.live:
            async def record(label, fn):
                start = time.monotonic()
                try:
                    row[label] = await fn()
                except Exception as e:
                    row[label] = {"error_class": type(e).__name__}
                row[label + "_ms"] = round((time.monotonic() - start) * 1000)
            async def old():
                return {"action": "reply", "text": await v1.reply(
                    [MessageEntry("p2", previous)] if previous else [], "p1", text)}
            async def new():
                if previous:
                    await v2.respond(i, Turn("p2", previous))
                d = await v2.respond(i, t)
                return {"action": d.action, "text": d.text, "emoji": d.emoji}
            await record("a", old)
            await record("b", new)
        result.append(row)
    summary = {"mode": "live" if args.live else "offline-gate",
               "cases": len(result), "v1_gate_mismatch": sum(r["v1_gate"] != (r["target"] != "ignore") for r in result),
               "v2_gate_mismatch": sum(r["v2_gate"] != (r["target"] != "ignore") for r in result)}
    if args.live:
        for label in ("a", "b"):
            summary[label] = {
                "failures": sum("error_class" in r[label] for r in result),
                "exact_actions": sum(r[label].get("action") == r["target"] for r in result),
                "median_ms": statistics.median(r[label + "_ms"] for r in result),
            }
        await client.close()
    return {"summary": summary, "results": result}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--live", action="store_true")
    p.add_argument("--group")
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--v1-model", default=os.getenv("OPENAI_MODEL", "gpt-4o-mini"))
    p.add_argument("--v2-model", default=os.getenv("CHAT_V2_MODEL") or "gpt-4o-mini")
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    if not 1 <= args.limit <= 100:
        p.error("--limit must be within 1..100")
    report = asyncio.run(run(args))
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report["summary"], ensure_ascii=False))
