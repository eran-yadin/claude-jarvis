# claude-jarvis

Jarvis-style voice assistant built on Claude. Plan: `PLAN.md`.

Two programs, one WebSocket:

- `brain/`  - thinks, calls tools, owns memory (rig now, server later)
- `client/` - talks to you (terminal now, voice in job 3), runs PC actions
- `jarvis-data/` - everything Jarvis saves; copy this dir to move to the server

## setup

```sh
uv sync                                      # client machine: brain + voice deps
# brain-only server: python3 -m venv .venv && .venv/bin/pip install -e .   (no voice deps)
cp jarvis-data/secrets.env.example jarvis-data/secrets.env   # then paste the key in an editor
chmod 600 jarvis-data/secrets.env
```

## run (job 1)

```sh
uv run uvicorn brain.main:app --host 127.0.0.1 --port 8765   # terminal 1
uv run python -m client.terminal                             # terminal 2
```

## offline test (fake model, no key, no cost)

```sh
uv run python -m tests.test_text_loop   # job 1: tool path + token check
uv run python -m tests.test_memory      # job 2: memory, history, restart
uv run python -m tests.test_voice_engines   # job 3: wake word / STT / TTS on a synthetic voice
bash tests/test_voice_loop.sh               # job 3: the live client through a virtual PipeWire mic
```

## memory (job 2)

- `jarvis-data/memory/core.md` - short facts, loaded into every conversation (capped at 8000 chars)
- `jarvis-data/memory/<topic>.md` - bigger topics, listed by name, read on demand
- `jarvis-data/history.sqlite` - every command and reply as text (no tool payloads), full-text searchable

All plain files: edit or delete them by hand any time. Tools: `memory_list`, `memory_read`, `memory_write`, `history_search`.

## voice (job 3)

```sh
uv run python -m client.setup_models          # once per machine, ~300 MB into ~/.local/share/jarvis/models
uv run python -m client.voice --echo          # try the voice path with no brain: it repeats what it heard
uv run python -m client.voice                 # the real thing (brain must be running)
uv run python -m client.ctl toggle            # mute / unmute   (also: mute, unmute, ptt, status)
```

Say "hey Jarvis", wait for the chime, talk. Say "hey Jarvis" while it talks to cut it off.
Settings are under `voice:` in `jarvis-data/config.yaml` (wake threshold, silence time, models, voice).

- Audio stays in RAM; only the transcript goes to the brain. Muted = mic frames dropped unread.
- `push_to_talk` mode never loads the wake word; `python -m client.ctl ptt` starts a recording.
- Every activation is logged to `~/.local/state/jarvis/activations.jsonl` (transcript, timings, whether it was sent).
- State for a bar/tray indicator: `$XDG_RUNTIME_DIR/jarvis-voice.state` (idle / recording / thinking / speaking / muted).
- Brain on another machine: `JARVIS_BRAIN_URL=ws://...` (for now via `ssh -N -L 8765:127.0.0.1:8765 nucserver`).

## job 1 is done when

Typing "what time is it" gets an answer that used the `get_time` tool.

Fill the TODOs in this order: `brain/llm.py` -> `brain/agent.py` -> `brain/main.py` -> `client/terminal.py`.
