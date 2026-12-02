"""Blocking link to the brain's WebSocket, with one reconnect on failure."""
import os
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

    def _connect(self):
        self.conn = connect(self.url, additional_headers={"Authorization": f"Bearer {self.token}"},
                            open_timeout=5)

    def ask(self, text: str, timeout: float = 60) -> str:
        for attempt in (1, 2):
            try:
                if self.conn is None:
                    self._connect()
                self.conn.send(text)
                return self.conn.recv(timeout=timeout)
            except Exception:
                self.close()
                if attempt == 2:
                    raise
        raise RuntimeError("unreachable")

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None
