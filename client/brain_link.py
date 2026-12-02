"""Blocking link to the brain's WebSocket, with one reconnect on failure."""
import json
import os
import threading
from pathlib import Path

from dotenv import load_dotenv
from websockets.sync.client import connect

load_dotenv(Path(__file__).resolve().parent.parent / "jarvis-data" / "secrets.env")

BRAIN_URL = os.environ.get("JARVIS_BRAIN_URL", "ws://127.0.0.1:8765/ws")


class BrainLink:
    def __init__(self, url: str = BRAIN_URL, token: str | None = None):
        self.url = url
        self.token = token if token is not None else os.environ.get("JARVIS_TOKEN", "")
        self.conn = None
        self.lock = threading.Lock()      # one question at a time on the connection

    def _connect(self):
        self.conn = connect(self.url, additional_headers={"Authorization": f"Bearer {self.token}"},
                            open_timeout=5)

    def ask(self, text: str, timeout: float = 60) -> str:
        """Whole reply at once."""
        return self.ask_stream(text, None, timeout)[0]

    def ask_stream(self, text: str, on_delta=None, timeout: float = 60) -> tuple[str, bool]:
        """Reply streamed: on_delta(piece) for each piece as the brain writes it.
        Returns (whole reply, expects_reply). Retries once on a broken connection,
        but only if nothing was received yet (never speaks half a reply twice)."""
        with self.lock:
            for attempt in (1, 2):
                got_any = False
                try:
                    if self.conn is None:
                        self._connect()
                    self.conn.send(json.dumps({"type": "ask", "text": text}))
                    while True:
                        msg = json.loads(self.conn.recv(timeout=timeout))
                        if msg.get("type") == "delta":
                            got_any = True
                            if on_delta:
                                on_delta(msg["text"])
                        elif msg.get("type") == "done":
                            return msg.get("text", ""), bool(msg.get("expects_reply"))
                except Exception:
                    self.close()
                    if attempt == 2 or got_any:
                        raise
            raise RuntimeError("unreachable")

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None
