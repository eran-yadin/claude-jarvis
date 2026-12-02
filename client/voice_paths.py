"""Where the voice client puts its control socket, state and activation log (no heavy imports)."""
import os
from pathlib import Path

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
SOCKET_PATH = RUNTIME / "jarvis-voice.sock"
STATE_PATH = RUNTIME / "jarvis-voice.state"          # for a bar/tray indicator
LOG_PATH = Path(os.environ.get("XDG_STATE_HOME", "~/.local/state")).expanduser() / "jarvis" / "activations.jsonl"
