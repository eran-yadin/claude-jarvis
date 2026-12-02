"""Brain service: one WebSocket per client, one conversation per connection.

Run: uv run uvicorn brain.main:app --host 127.0.0.1 --port 8765
Auth: the client sends "Authorization: Bearer <JARVIS_TOKEN>" on connect.

Protocol:
- plain text in -> the whole reply as plain text out (simple clients, tests)
- {"type": "ask", "text": "..."} in -> the reply streams out as it is written:
    {"type": "delta", "text": "piece"} ... then
    {"type": "done", "text": "<whole reply>", "expects_reply": true|false}
  expects_reply = Jarvis asked something (a confirm question, or a reply ending in "?"),
  so the client should keep listening for the answer without the wake word.
"""
import asyncio
import json
import logging
import secrets

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from .agent import Agent
from .config import JARVIS_TOKEN

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("jarvis.brain")
app = FastAPI()


def _token_ok(websocket: WebSocket) -> bool:
    if not JARVIS_TOKEN:
        return False   # no token configured = refuse everyone
    header = websocket.headers.get("authorization", "")
    sent = header.removeprefix("Bearer ").strip()
    return secrets.compare_digest(sent.encode(), JARVIS_TOKEN.encode())


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    if not _token_ok(websocket):
        log.warning("rejected connection from %s: bad or missing token", websocket.client)
        await websocket.close(code=4401, reason="unauthorized")
        return
    try:
        peer = websocket.client
        agent = Agent(client=f"{peer.host}:{peer.port}" if peer else "")   # one conversation per connection
    except Exception as e:
        log.error("could not start agent: %s", e)
        await websocket.send_text(f"Brain error: {e}")
        await websocket.close(code=1011)
        return
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except ValueError:
                msg = None
            if isinstance(msg, dict) and msg.get("type") == "ask":
                await _stream_reply(websocket, agent, str(msg.get("text", "")))
                continue
            try:
                reply = await asyncio.to_thread(agent.handle, raw)
            except Exception as e:
                log.exception("agent failed")
                reply = f"Sorry, something went wrong: {e}"
            await websocket.send_text(reply)
    except WebSocketDisconnect:
        pass


async def _stream_reply(websocket: WebSocket, agent: Agent, text: str):
    """Run the agent in a worker thread and forward each piece of the reply as it comes."""
    loop = asyncio.get_running_loop()
    pieces: asyncio.Queue = asyncio.Queue()

    def on_text(piece: str):                     # called from the worker thread
        loop.call_soon_threadsafe(pieces.put_nowait, piece)

    work = asyncio.ensure_future(asyncio.to_thread(agent.handle, text, on_text))
    while not work.done():
        getter = asyncio.ensure_future(pieces.get())
        await asyncio.wait({getter, work}, return_when=asyncio.FIRST_COMPLETED)
        if getter.done():
            await websocket.send_text(json.dumps({"type": "delta", "text": getter.result()}))
        else:
            getter.cancel()
    while not pieces.empty():                    # pieces queued before the worker finished
        await websocket.send_text(json.dumps({"type": "delta", "text": pieces.get_nowait()}))
    try:
        reply, expects = work.result(), agent.expects_reply
    except Exception as e:
        log.exception("agent failed")
        reply, expects = f"Sorry, something went wrong: {e}", False
        await websocket.send_text(json.dumps({"type": "delta", "text": reply}))
    await websocket.send_text(json.dumps({"type": "done", "text": reply, "expects_reply": expects}))
