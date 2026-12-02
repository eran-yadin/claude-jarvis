"""Offline check of job 2 (memory + history) with a fake model: no API key, no cost.

"Remembers something from yesterday after a restart" = a fresh Agent (as after
a brain restart) sees what an earlier one saved, both in core memory and history.

Run: uv run python -m tests.test_memory
"""
import os
import shutil
import tempfile
from pathlib import Path

_tmp = Path(tempfile.mkdtemp(prefix="jarvis-test-"))
shutil.copy(Path(__file__).resolve().parent.parent / "jarvis-data" / "config.yaml", _tmp)
os.environ["JARVIS_DATA"] = str(_tmp)

from brain import history, memory          # noqa: E402
from brain.agent import Agent               # noqa: E402
from brain.llm import LLMReply              # noqa: E402
from brain.tools import run_tool            # noqa: E402


class FakeLLM:
    """Scripted model: a list of replies, plus a record of every system prompt it saw."""
    def __init__(self, script):
        self.script = list(script)
        self.systems = []

    def chat(self, system, messages, tools, on_text=None):
        self.systems.append(system)
        return self.script.pop(0)


def tool_call(name, inp):
    return LLMReply(tool_calls=[{"id": "t1", "name": name, "input": inp}],
                    raw_content=[{"type": "tool_use", "id": "t1", "name": name, "input": inp}])


def say(text):
    return LLMReply(text=text, raw_content=[{"type": "text", "text": text}])


# day 1: the user tells Jarvis a fact, the model saves it
llm1 = FakeLLM([tool_call("memory_write", {"name": "core", "text": "- my bike lock code is in the blue drawer"}),
                say("Got it, I'll remember that.")])
a1 = Agent(llm=llm1)
assert a1.handle("remember my bike lock code is in the blue drawer") == "Got it, I'll remember that."
assert "blue drawer" in memory.read("core")
print("memory_write OK")

# "restart": a brand new agent, new conversation
llm2 = FakeLLM([say("It's in the blue drawer.")])
a2 = Agent(llm=llm2)
a2.handle("where is my bike lock code?")
assert "blue drawer" in llm2.systems[0], "core memory was not loaded into the new conversation"
assert a2.conversation_id != a1.conversation_id
print("core memory loaded after restart OK")

# history: the old conversation is searchable
hits = history.search("bike lock")
assert any(h["conversation"] == a1.conversation_id and h["role"] == "user" for h in hits), hits
assert "blue drawer" in run_tool("history_search", {"query": "lock drawer"})
assert run_tool("history_search", {"query": "zebra"}) == "no matches"
history.search('") OR 1=1 --')   # odd input must not raise
recent = run_tool("history_recent", {"hours": 1})
assert "bike lock" in recent and "where is my bike lock code" in recent, recent
assert recent.index("remember my bike lock") < recent.index("where is my bike lock")   # oldest first
print("history search + recent OK")

# safety: memory names cannot escape memory/
for bad in ("../secrets.env", "/etc/passwd", "core/../../x", ""):
    out = run_tool("memory_write", {"name": bad, "text": "x"})
    assert out.startswith("error:"), (bad, out)
assert not (_tmp / "secrets.env").exists()
print("path escape refused OK")

# other files are listed in the prompt, not inlined
run_tool("memory_write", {"name": "people", "text": "- Dana: sister"})
ctx = memory.core_context()
assert "people.md" in ctx and "Dana" not in ctx
assert memory.read("people").strip() == "- Dana: sister"
run_tool("memory_write", {"name": "people", "text": "- Dana: sister, lives in Haifa", "mode": "replace"})
assert memory.read("people").count("Dana") == 1
print("list / replace OK")

shutil.rmtree(_tmp)
print("ALL OK")
