"""Synthetic A/B runner. No Discord token, no user content, no calls unless --live."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import math
import random
from pathlib import Path
import statistics
import time

from bot.characters.loader import load_character
from bot.config import Settings
from bot.conversation.engine import Engine, Turn, can_consider
from bot.conversation.provider import OpenAIResponses
from bot.memory.conversation_store import MessageEntry
from bot.services.chat_engine import ChatEngine


ACTIONS = {"reply", "react", "ignore"}
EVENTS = {"mention", "reply_to_bot", "name_address", "ambient", "third_party_reply"}
DIRECTIONS = {"mention", "reply_to_bot", "name_address"}
DIMENSIONS = ("naturalidade", "continuidade", "persona", "contexto", "tamanho", "variedade", "ferramentas")


def load_cases():
    path = Path(__file__).with_name("scenarios.psv")
    lines = (line for line in path.read_text().splitlines() if line and not line.startswith("#"))
    cases = []
    for i, line in enumerate(lines, 1):
        group, target, event, text, previous = line.split("|")
        if not group or target not in ACTIONS or event not in EVENTS or not text.strip():
            raise ValueError(f"invalid evaluation scenario {i}")
        cases.append((f"{i:03d}", group, target, event, text, previous))
    return cases


def is_acceptable(target, action, text):
    if action == target:
        return action != "reply" or bool(text.strip())
    # A brief human acknowledgement can work where a reaction is preferred.
    return target == "react" and action == "reply" and 0 < len(text.split()) <= 8


def summarize_turns(rows):
    timings = sorted(row["ms"] for row in rows)
    replies = [row["text"] for row in rows if row.get("action") == "reply" and row.get("text")]
    normalized = [" ".join(text.casefold().split()) for text in replies]
    return {
        "failures": sum("error_class" in row for row in rows),
        "exact_actions": sum(row.get("action") == row["target"] for row in rows),
        "acceptable_actions_proxy": sum(
            is_acceptable(row["target"], row.get("action"), row.get("text", "")) for row in rows
        ),
        "median_ms": statistics.median(timings),
        "p95_ms": timings[math.ceil(.95 * len(timings)) - 1],
        "median_reply_chars": statistics.median(map(len, replies)) if replies else None,
        "duplicate_replies_exact": len(normalized) - len(set(normalized)),
    }


def blind_review(report, seed):
    rng = random.Random(seed)
    rows, answer_key = [], {}
    for row in report["results"]:
        labels = ["a", "b"]
        rng.shuffle(labels)
        answer_key[row["case"]] = labels
        rows.append({
            **{key: row[key] for key in ("case", "group", "event", "text", "previous", "target")},
            "alternativas": [
                {key: row[label][key] for key in ("action", "text", "emoji", "error_class") if key in row[label]}
                for label in labels
            ],
            "notas": [dict.fromkeys(DIMENSIONS), dict.fromkeys(DIMENSIONS)],
            "falha_critica": [None, None],
        })
    return {"casos": rows}, answer_key


async def run(args):
    cases = [c for c in load_cases() if not args.group or c[1] == args.group][:args.limit]
    if not cases:
        raise ValueError("nenhum cenário corresponde aos filtros")
    result = []
    if args.live:
        from openai import AsyncOpenAI
        key = os.environ["OPENAI_API_KEY"]
        client = AsyncOpenAI(api_key=key, max_retries=0, timeout=12)
        settings = Settings(discord_token="fixture", openai_api_key=key, openai_model=args.v1_model)
        v1 = ChatEngine(load_character("bot/characters/default.json"), settings)
        # Keep production defaults intact. Cap the evaluation client's retries and wait.
        v1._client = v1_client = v1._client.with_options(max_retries=0, timeout=12)
        v2 = Engine(OpenAIResponses(client, args.v2_model))
    for i, (case, group, want, event, text, previous) in enumerate(cases, 1):
        t = Turn("p1", text, reply_to="ayla" if event == "reply_to_bot" else None,
                 directed=event in {"mention", "reply_to_bot"}, others_reply=event == "third_party_reply")
        v1_gate = True  # Baseline in its configured channel, fixed in this dataset.
        v2_gate = can_consider(t)
        row = {"case": case, "group": group, "target": want, "event": event,
               "text": text, "previous": previous,
               "addressed": event in DIRECTIONS, "v1_gate": v1_gate, "v2_gate": v2_gate}
        if args.live:
            async def record(label, fn):
                start = time.monotonic()
                try:
                    row[label] = await asyncio.wait_for(fn(), timeout=14)
                except Exception as e:
                    row[label] = {"error_class": type(e).__name__}
                row[label + "_ms"] = round((time.monotonic() - start) * 1000)
            async def old():
                return {"action": "reply", "text": await v1.reply(
                    [MessageEntry("p2", previous)] if previous else [], "p1", text)}
            async def new():
                if previous:
                    await v2.respond(i, Turn("p2", previous, others_reply=True))
                d = await v2.respond(i, t)
                return {"action": d.action, "text": d.text, "emoji": d.emoji}
            await record("a", old)
            await record("b", new)
        result.append(row)
    summary = {"mode": "live" if args.live else "offline-gate",
               "cases": len(result), "v1_gate_mismatch": sum(r["v1_gate"] != r["addressed"] for r in result),
               "v2_gate_mismatch": sum(r["v2_gate"] != r["addressed"] for r in result)}
    if args.live:
        summary["models"] = {"a": args.v1_model, "b": args.v2_model}
        for label in ("a", "b"):
            summary[label] = summarize_turns([
                {**row[label], "target": row["target"], "ms": row[label + "_ms"]} for row in result
            ])
        await v1_client.close()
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
    p.add_argument("--blind-dir", type=Path)
    p.add_argument("--seed", type=int, default=20261206)
    args = p.parse_args()
    if args.blind_dir and not args.live:
        p.error("--blind-dir exige --live")
    if args.group and args.group not in {case[1] for case in load_cases()}:
        p.error("--group desconhecido")
    if not 1 <= args.limit <= 100:
        p.error("--limit must be within 1..100")
    report = asyncio.run(run(args))
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if args.blind_dir:
        args.blind_dir.mkdir(parents=True, exist_ok=True)
        review, key = blind_review(report, args.seed)
        for filename, data in (("avaliacao-cega.json", review), ("gabarito.json", key)):
            (args.blind_dir / filename).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report["summary"], ensure_ascii=False))
