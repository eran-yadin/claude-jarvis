"""Job 3 client: say "hey Jarvis", talk, hear the answer.

Run:   uv run python -m client.voice            (talks to the brain)
       uv run python -m client.voice --echo     (no brain: repeats what it heard)
Control (mute, push-to-talk): uv run python -m client.ctl {toggle|mute|unmute|ptt|status}

Privacy, enforced here:
- Mic audio lives only in a small RAM queue. Before the wake word each 80 ms
  frame is scored and dropped. Nothing is written to disk.
- Recording stops on silence, on no speech, or at max_record_seconds.
- Only the transcript text goes to the brain.
- Muted = frames are dropped unread. push_to_talk mode never loads the wake word.
- Every activation (even an empty one) is logged locally to
  ~/.local/state/jarvis/activations.jsonl, so false wakes are visible.
"""
import argparse
import json
import logging
import os
import queue
import signal
import socket
import subprocess
import threading
import time
from datetime import datetime

import numpy as np
import sounddevice as sd

from brain.config import CONFIG

from .brain_link import BrainLink
from .engines import FRAME, RATE, SpeechToText, TextToSpeech, WakeWord, chime
from .voice_paths import LOG_PATH, SOCKET_PATH, STATE_PATH

log = logging.getLogger("jarvis.voice")

FRAME_S = FRAME / RATE                               # 0.08 s


def bind_control() -> socket.socket:
    """Take the control socket, or refuse to start if another client holds it."""
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.connect(str(SOCKET_PATH))
        raise SystemExit("another Jarvis voice client is already running "
                         "(python -m client.ctl status)")
    except (FileNotFoundError, ConnectionRefusedError):
        pass                                          # none, or a stale file from a crash
    finally:
        probe.close()
    SOCKET_PATH.unlink(missing_ok=True)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(SOCKET_PATH))
    os.chmod(SOCKET_PATH, 0o600)
    srv.listen(4)
    return srv


class Player:
    """Plays one float32 clip; can be stopped mid-way (interrupt).

    Callback-driven: PortAudio pulls samples, no thread of ours writes to the
    stream, so stopping it mid-clip is safe. The stream is opened per clip and
    ends itself, so an idle Jarvis holds no open audio output (which would keep
    the PipeWire idle-inhibit service from letting the screen sleep).
    """
    def __init__(self):
        self.stream = None
        self.audio = np.zeros(0, np.float32)
        self.pos = 0
        self.done = threading.Event()
        self.done.set()

    def _callback(self, outdata, frames, t, status):
        chunk = self.audio[self.pos:self.pos + frames]
        self.pos += frames
        outdata[:len(chunk), 0] = chunk
        outdata[len(chunk):, 0] = 0
        if len(chunk) < frames:
            raise sd.CallbackStop

    def play(self, audio: np.ndarray, rate: int):
        self.stop()
        self.audio, self.pos = audio.astype(np.float32), 0
        self.done.clear()
        self.stream = sd.OutputStream(samplerate=rate, channels=1, dtype="float32",
                                      device=os.environ.get("JARVIS_OUTPUT_DEVICE") or None,
                                      callback=self._callback, finished_callback=self.done.set)
        self.stream.start()

    @property
    def playing(self) -> bool:
        return not self.done.is_set()

    def stop(self):
        if self.stream is not None:
            try:
                self.stream.abort()
                self.stream.close()
            except Exception:
                log.exception("could not stop playback")
            self.stream = None
        self.done.set()


class VoiceClient:
    def __init__(self, cfg: dict, echo: bool = False, mode: str | None = None):
        self.cfg = cfg
        self.mode = mode or cfg.get("listen_mode", "wake_word")
        self.echo = echo
        self.max_frames = int(cfg.get("max_record_seconds", 15) / FRAME_S)
        self.silence_frames = int(cfg.get("silence_seconds", 0.8) / FRAME_S)
        self.no_speech_frames = int(cfg.get("no_speech_seconds", 4) / FRAME_S)

        print("loading voice models...", flush=True)
        self.wake = WakeWord(cfg) if self.mode == "wake_word" else None
        self.stt = SpeechToText(cfg)
        self.tts = TextToSpeech(cfg)
        self.brain = None if echo else BrainLink()
        self.player = Player()

        self.frames: queue.Queue = queue.Queue(maxsize=50)   # ~4 s of audio, RAM only
        self.control: queue.Queue = queue.Queue()
        self.state = ""
        self.muted = False
        self.noise = 100.0                                    # running noise-floor RMS
        self.zero_frames = 0                                  # run of all-zero frames (muted mic?)
        self.silence_notified = False                         # desktop popup at most once per run
        self._set_state("idle")

    # --- plumbing -------------------------------------------------------
    def _set_state(self, state: str):
        if state != self.state:
            self.state = state
            STATE_PATH.write_text(state)
            print(f"[{state}]", flush=True)

    def _on_audio(self, indata, frames, t, status):
        try:
            self.frames.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass   # we're busy (thinking/speaking): drop, never buffer more

    def _drain(self):
        while not self.frames.empty():
            self.frames.get_nowait()

    def _control_server(self, srv: socket.socket):
        while True:
            conn, _ = srv.accept()
            with conn:
                cmd = conn.recv(64).decode().strip()
                if cmd in ("mute", "unmute", "toggle", "ptt"):
                    self.control.put(cmd)
                    conn.sendall(b"ok\n")
                elif cmd == "status":
                    conn.sendall(f"{'muted' if self.muted else self.state} mode={self.mode}\n".encode())
                else:
                    conn.sendall(b"unknown command\n")

    def _beep(self, up=True):
        if self.cfg.get("chime", True):
            self.player.play(chime(self.tts.rate, up), self.tts.rate)

    def _notify(self, text):
        subprocess.run(["notify-send", "-a", "Jarvis", "-t", "2000", "Jarvis", text],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    def _log(self, entry: dict):
        try:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False, default=float) + "\n")
        except Exception:
            log.exception("could not write the activation log")

    def _check_silence(self, frame):
        """A real mic is never exactly 0. ~3 s of pure zeros = muted at the system level."""
        if frame.any():
            if self.zero_frames >= 40:
                print("  (mic is back)", flush=True)
            self.zero_frames = 0
            return
        self.zero_frames += 1
        if self.zero_frames == 40:
            msg = "the mic gives pure silence - is it muted? (pactl set-source-mute @DEFAULT_SOURCE@ 0)"
            print(f"  WARNING: {msg}", flush=True)
            if not self.silence_notified:
                self.silence_notified = True
                self._notify(msg)

    # --- control --------------------------------------------------------
    def _handle_control(self) -> str | None:
        """Apply mute commands; return 'ptt' if a push-to-talk press is waiting."""
        ptt = None
        while not self.control.empty():
            cmd = self.control.get_nowait()
            if cmd == "ptt":
                ptt = None if self.muted else "ptt"
                continue
            want = {"mute": True, "unmute": False, "toggle": not self.muted}[cmd]
            if want != self.muted:
                self.muted = want
                self.player.stop()
                self._beep(up=not want)
                self._notify("muted - not listening" if want else "listening again")
                if self.wake:
                    self.wake.reset()
                self._set_state("muted" if want else "idle")
        return ptt

    # --- main loop ------------------------------------------------------
    def run(self, srv: socket.socket):
        threading.Thread(target=self._control_server, args=(srv,), daemon=True).start()
        how = "say 'hey Jarvis'" if self.mode == "wake_word" else "run: python -m client.ctl ptt"
        print(f"ready ({how}). Ctrl-C to quit.", flush=True)
        with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=FRAME,
                            device=os.environ.get("JARVIS_INPUT_DEVICE") or self.cfg.get("input_device"), callback=self._on_audio):
            while True:
                frame = self.frames.get()
                self._check_silence(frame)
                if self._handle_control() == "ptt":
                    self._listen("ptt", None)
                    continue
                if self.muted:
                    continue                              # dropped unread
                score = self.wake.score(frame) if self.wake else 0.0
                fired = self.wake is not None and score >= self.wake.threshold
                if self.state == "speaking":
                    if fired:                             # "hey Jarvis" while it talks = interrupt
                        self.player.stop()
                        self._listen("interrupt", score)
                    elif not self.player.playing:
                        self.player.stop()                # close the finished stream
                        self._set_state("idle")
                    continue
                rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
                if rms < self.noise * 3:
                    self.noise = 0.95 * self.noise + 0.05 * max(rms, 10)
                if fired:
                    self._listen("wake", score)

    def _record(self) -> np.ndarray:
        """Collect frames until silence after speech, no speech, or the hard limit."""
        self._set_state("recording")
        self._drain()
        self._beep(up=True)
        threshold = max(self.noise * 3, 300)
        got, heard, quiet = [], False, 0
        while len(got) < self.max_frames:
            frame = self.frames.get()
            if self._handle_control() is not None or self.muted:
                break
            got.append(frame)
            if len(got) <= 3:
                continue                                  # skip the chime
            loud = np.sqrt(np.mean(frame.astype(np.float32) ** 2)) > threshold
            heard |= loud
            quiet = 0 if loud else quiet + 1
            if heard and quiet >= self.silence_frames:
                break
            if not heard and len(got) >= self.no_speech_frames:
                break
        return np.concatenate(got) if got and heard else np.zeros(0, np.int16)

    def _listen(self, trigger: str, score):
        entry = {"ts": datetime.now().isoformat(timespec="seconds"), "trigger": trigger,
                 "wake_score": round(float(score), 2) if score is not None else None}
        audio = self._record()
        if self.wake:
            self.wake.reset()
        entry["audio_s"] = round(len(audio) / RATE, 1)
        self._set_state("thinking")
        t = time.monotonic()
        text = self.stt.transcribe(audio) if len(audio) else ""
        entry["stt_ms"] = int((time.monotonic() - t) * 1000)
        entry["transcript"] = text
        if not text:
            entry["sent"] = False
            self._log(entry)
            print("  (heard nothing)", flush=True)
            self._drain()
            self._set_state("muted" if self.muted else "idle")
            return
        print(f"  you: {text}", flush=True)
        t = time.monotonic()
        if self.echo:
            reply, entry["sent"] = f"You said: {text}", False
        else:
            entry["sent"] = True                          # the transcript is what leaves this machine
            try:
                reply = self.brain.ask(text)
            except Exception as e:
                log.warning("brain unreachable: %s", e)
                reply = "I can't reach my brain right now."
        entry["brain_ms"] = int((time.monotonic() - t) * 1000)
        print(f"  jarvis: {reply}", flush=True)
        t = time.monotonic()
        speech = self.tts.synth(reply)
        entry["tts_ms"] = int((time.monotonic() - t) * 1000)
        entry["reply"] = reply
        self._log(entry)
        print(f"  ({entry['stt_ms']} ms stt, {entry['brain_ms']} ms brain, {entry['tts_ms']} ms tts)", flush=True)
        self._drain()
        if self.muted:
            return
        self.player.play(speech, self.tts.rate)
        self._set_state("speaking")


def main():
    p = argparse.ArgumentParser(description="Jarvis voice client")
    p.add_argument("--echo", action="store_true", help="no brain: repeat what was heard (test the voice path)")
    p.add_argument("--mode", choices=["wake_word", "push_to_talk"], help="override listen_mode from config.yaml")
    p.add_argument("--list-devices", action="store_true", help="show audio devices and exit")
    args = p.parse_args()
    logging.basicConfig(level=logging.WARNING)
    if args.list_devices:
        print(sd.query_devices())
        return
    def on_term(*_):
        raise KeyboardInterrupt                           # `kill` quits cleanly, like Ctrl-C
    signal.signal(signal.SIGTERM, on_term)
    # a client started in the background (`&` in a script) inherits "ignore Ctrl-C";
    # take it back, or the client can never be stopped politely
    signal.signal(signal.SIGINT, signal.default_int_handler)
    srv = bind_control()                                  # before anything writes the state file
    client = None
    try:
        client = VoiceClient(CONFIG["voice"], echo=args.echo, mode=args.mode)
        client.run(srv)
    except KeyboardInterrupt:
        print()
    finally:
        if client:
            client.player.stop()
        SOCKET_PATH.unlink(missing_ok=True)
        STATE_PATH.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
