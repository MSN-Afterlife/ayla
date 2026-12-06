import json

from bot.conversation.models import Decision
from bot.conversation.rendering import REACTIONS


SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["reply", "react", "ignore"]},
        "text": {"type": "string"},
        "emoji": {"type": "string", "enum": sorted(REACTIONS | {""})},
    },
    "required": ["action", "text", "emoji"],
    "additionalProperties": False,
}


class OpenAIResponses:
    def __init__(self, client, model: str, *, max_output_tokens: int = 280):
        self.client = client
        self.model = model
        self.max_output_tokens = max_output_tokens

    async def generate(self, messages: list[dict[str, str]]) -> Decision:
        response = await self.client.responses.create(
            model=self.model, input=messages, store=False, max_output_tokens=self.max_output_tokens,
            text={"format": {"type": "json_schema", "name": "ayla_dialogue",
                             "strict": True, "schema": SCHEMA}},
        )
        if response.status != "completed" or not response.output_text:
            raise ValueError("incomplete conversational response")
        data = json.loads(response.output_text)
        if data["action"] not in {"reply", "react", "ignore"}:
            raise ValueError("invalid dialogue action")
        return Decision(data["action"], data["text"], data["emoji"])
