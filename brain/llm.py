"""The model behind one small interface.

Why: agent.py should not know which provider it is talking to. Swapping
Claude for a local model later = a second class here + one line in config.yaml.
"""
from dataclasses import dataclass, field

import anthropic

from .config import ANTHROPIC_API_KEY, CONFIG


@dataclass
class LLMReply:
    text: str = ""                                   # what to say, if anything
    tool_calls: list = field(default_factory=list)   # [{"id", "name", "input"}]
    raw_content: list = field(default_factory=list)  # provider blocks, to append to history
    input_tokens: int = 0
    cached_tokens: int = 0                           # part of input_tokens read from the cache
    output_tokens: int = 0


class AnthropicLLM:
    def __init__(self):
        if not ANTHROPIC_API_KEY:
            raise RuntimeError("ANTHROPIC_API_KEY is empty - put it in jarvis-data/secrets.env")
        self.client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        self.model = CONFIG["llm"]["model"]
        self.max_tokens = CONFIG["llm"]["max_tokens"]
        self.effort = CONFIG["llm"].get("effort", "low")

    def chat(self, system: str, messages: list, tools: list, on_text=None) -> LLMReply:
        """One model call. Streams; on_text(piece) gets each bit of spoken text as it arrives.

        Cached: tools + system are a stable prefix (the clock goes in the user turn, not
        here), and the top-level marker also caches the conversation so far.
        Effort is low by default: for short spoken answers thinking mostly adds delay.
        """
        with self.client.messages.stream(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=messages,
            tools=tools,
            cache_control={"type": "ephemeral"},
            output_config={"effort": self.effort},
        ) as stream:
            for event in stream:
                if event.type == "text" and on_text:
                    on_text(event.text)
            response = stream.get_final_message()
        reply = LLMReply(raw_content=list(response.content))
        texts = []
        for block in response.content:
            if block.type == "text":
                texts.append(block.text)
            elif block.type == "tool_use":
                reply.tool_calls.append({"id": block.id, "name": block.name, "input": block.input})
        reply.text = " ".join(t.strip() for t in texts if t.strip())
        if response.stop_reason == "refusal":
            reply.text = reply.text or "Sorry, I can't help with that."
            reply.tool_calls = []
        elif response.stop_reason == "max_tokens" and reply.tool_calls:
            reply.tool_calls = []                       # a cut-off tool input is never run
            reply.text = reply.text or "Sorry, that answer got cut off."
        u = response.usage
        reply.input_tokens = u.input_tokens + (u.cache_read_input_tokens or 0) + (u.cache_creation_input_tokens or 0)
        reply.cached_tokens = u.cache_read_input_tokens or 0
        reply.output_tokens = u.output_tokens
        return reply


def get_llm():
    provider = CONFIG["llm"]["provider"]
    if provider == "anthropic":
        return AnthropicLLM()
    raise ValueError(f"unknown llm provider: {provider}")
