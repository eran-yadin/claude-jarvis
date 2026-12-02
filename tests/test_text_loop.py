"""Offline check of the job 1 path with a fake model: no API key, no cost.

Run: uv run python -m tests.test_text_loop
"""
import asyncio
import json
import os
import threading
import time

import shutil
import tempfile
from pathlib import Path

os.environ["JARVIS_TOKEN"] = "test-token"
# throwaway data dir so the test never touches the real memory/history
_tmp = Path(tempfile.mkdtemp(prefix="jarvis-test-"))
shutil.copy(Path(__file__).resolve().parent.parent / "jarvis-data" / "config.yaml", _tmp)
os.environ["JARVIS_DATA"] = str(_tmp)

import uvicorn
import websockets

from brain import agent as agent_mod
from brain import main as main_mod
from brain.llm import LLMReply


class FakeLLM:
    """Asks for get_time once, then answers with what the tool returned, streamed in pieces.
    "ask me" -> answers with a question (expects_reply)."""
    def chat(self, system, messages, tools, on_text=None):
        last = messages[-1]["content"]
        if isinstance(last, list) and last and last[0].get("type") == "tool_result":
            text = f"It is {last[0]['content']}. Anything else?" if "ask me" in str(messages) else f"It is {last[0]['content']}."
            for i in range(0, len(text), 7):          # stream like the real model does
                if on_text:
                    on_text(text[i:i + 7])
            return LLMReply(text=text, raw_content=[{"type": "text", "text": text}])
        assert "[now: " in last[-1]["text"], "the clock rides in the user turn"
        return LLMReply(tool_calls=[{"id": "t1", "name": "get_time", "input": {}}],
                        raw_content=[{"type": "tool_use", "id": "t1", "name": "get_time", "input": {}}])


main_mod.JARVIS_TOKEN = "test-token"
main_mod.Agent = lambda **kw: agent_mod.Agent(llm=FakeLLM(), **kw)


async def check():
    url = "ws://127.0.0.1:8799/ws"
    async with websockets.connect(url, additional_headers={"Authorization": "Bearer test-token"}) as c:
        await c.send("what time is it")
        reply = await c.recv()
        assert reply.startswith("It is "), reply
        print("tool path OK:", reply)
        await c.send(json.dumps({"type": "ask", "text": "what time is it"}))
        deltas, done = [], None
        while done is None:
            m = json.loads(await c.recv())
            if m["type"] == "delta":
                deltas.append(m["text"])
            else:
                done = m
        assert len(deltas) > 2 and "".join(deltas) == done["text"], (deltas, done)
        assert done["expects_reply"] is False, done
        print(f"streaming OK: {len(deltas)} pieces -> {done['text']!r}")
        await c.send(json.dumps({"type": "ask", "text": "ask me something"}))
        while (m := json.loads(await c.recv()))["type"] != "done":
            pass
        assert m["expects_reply"] is True and m["text"].endswith("?"), m
        print("expects_reply OK on a question")
    async with websockets.connect(url, additional_headers={"Authorization": "Bearer wrong"}) as c:
        try:
            await c.recv()
            raise AssertionError("bad token was accepted")
        except websockets.ConnectionClosed as e:
            assert e.rcvd.code == 4401, e.rcvd
            print("bad token rejected OK (4401)")


server = uvicorn.Server(uvicorn.Config(main_mod.app, host="127.0.0.1", port=8799, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
while not server.started:
    time.sleep(0.05)
asyncio.run(check())
server.should_exit = True

# a long quiet starts a new conversation (memory and history stay)
a = agent_mod.Agent(llm=FakeLLM())
a.handle("what time is it")
assert len(a.messages) == 4
a.last_active -= agent_mod.IDLE_RESET_S + 1
a.handle("what time is it")
assert len(a.messages) == 4, "old conversation should have been dropped"
print("idle reset OK")
print("ALL OK")
