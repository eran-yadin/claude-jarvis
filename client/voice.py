"""Job 3 client: say "hey Jarvis", talk, hear the answer, keep talking.

Run:   uv run python -m client.voice            (talks to the brain)
       uv run python -m client.voice --echo     (no brain: repeats what it heard)
Control (mute, push-to-talk): uv run python -m client.ctl {toggle|mute|unmute|ptt|status}

Conversation flow:
- "hey Jarvis" (or push-to-talk) -> record until you stop -> transcribe.
- The reply streams from the brain and is spoken sentence by sentence, so the first
  words come while the rest is still being written.
- After he finishes, he keeps listening for follow_up_seconds (longer when he asked
  you something): just talk, no wake word. Quiet -> back to waiting for "hey Jarvis".
- "thanks / that's all / never mind" ends the conversation right away.
- "hey Jarvis" while he thinks or talks interrupts him.

Privacy, enforced here:
- Mic audio lives only in a small RAM queue. Before the wake word each 80 ms
  frame is scored and dropped. Nothing is written to disk.
- Recording stops on silence, on no speech, or at max_record_seconds. The follow-up
  window is time-limited too, and only starts right after he spoke.
- Only the transcript text goes to the brain.
- Muted = frames are dropped unread, and any follow-up window is closed.
  push_to_talk mode never loads the wake word.
- Every activation (even an empty one) is logged locally to
  ~/.local/state/jarvis/activations.jsonl, so false wakes are visible.
"""
import argparse
import collections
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
from .speech import Sentences, is_goodbye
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
    """Plays clips back to back as they are fed in; can be stopped mid-way (interrupt).

    Callback-driven: PortAudio pulls samples, no thread of ours writes to the
    stream, so stopping it mid-clip is safe. A stream lives for one reply: open(),
    feed() each sentence as it is ready (silence fills any gap), finish() when no
    more are coming. It ends by itself after the last clip, so an idle Jarvis holds no
    open audio output (which would keep the PipeWire idle-inhibit service from
    letting the screen sleep).
    """
    def __init__(self):
        self.stream = None
        self.lock = threading.Lock()
        self.clips: collections.deque = collections.deque()
        self.cur = np.zeros(0, np.float32)
        self.pos = 0
        self.closed = True                            # no more clips coming
        self.done = threading.Event()
        self.done.set()

    def _callback(self, outdata, frames, t, status):
        out, n = outdata[:, 0], 0
        with self.lock:
            while n < frames:
                if self.pos >= len(self.cur):
                    if not self.clips:
                        break
                    self.cur, self.pos = self.clips.popleft(), 0
                    continue
                k = min(frames - n, len(self.cur) - self.pos)
                out[n:n + k] = self.cur[self.pos:self.pos + k]
                n += k
                self.pos += k
            out[n:] = 0
            if n < frames and self.closed:
                raise sd.CallbackStop

    def open(self, rate: int):
        self.stop()
        with self.lock:
            self.clips.clear()
            self.cur, self.pos, self.closed = np.zeros(0, np.float32), 0, False
        self.done.clear()
        self.stream = sd.OutputStream(samplerate=rate, channels=1, dtype="float32",
                                      device=os.environ.get("JARVIS_OUTPUT_DEVICE") or None,
                                      callback=self._callback, finished_callback=self.done.set)
        self.stream.start()

    def feed(self, audio: np.ndarray):
        with self.lock:
            self.clips.append(audio.astype(np.float32))

    def finish(self):
        with self.lock:
            self.closed = True

    def play(self, audio: np.ndarray, rate: int):
        self.open(rate)
        self.feed(audio)
        self.finish()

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


class Turn:
    """One reply being fetched and spoken in a worker thread."""
    def __init__(self):
        self.cancel = threading.Event()
        self.done = threading.Event()             # worker finished (all audio handed to the player)
        self.expects_reply = False


class VoiceClient:
    def __init__(self, cfg: dict, echo: bool = False, mode: str | None = None):
        self.cfg = cfg
        self.mode = mode or cfg.get("listen_mode", "wake_word")
        self.echo = echo
        self.max_frames = int(cfg.get("max_record_seconds", 15) / FRAME_S)
        self.silence_frames = int(cfg.get("silence_seconds", 0.8) / FRAME_S)
        self.no_speech_frames = int(cfg.get("no_speech_seconds", 4) / FRAME_S)
        self.follow_up_s = float(cfg.get("follow_up_seconds", 6))
        self.follow_up_question_s = float(cfg.get("follow_up_question_seconds", 10))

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
        self.turn: Turn | None = None                         # the reply in progress
        self.listen_until = 0.0                               # end of the follow-up window
        self.listen_from = 0.0                                # ignore the room echo of his last word
        self.recent: collections.deque = collections.deque(maxlen=4)   # frames just before speech starts
        self.loud_run = 0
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
            pass   # we're busy (transcribing): drop, never buffer more

    def _drain(self):
        while not self.frames.empty():
            self.frames.get_nowait()

    def _control_server(self, srv: socket.socket):
        while True:
            conn, _ = srv.accept()
            try:                                      # a caller that hangs up early must not kill controls
                with conn:
                    conn.settimeout(2)
                    cmd = conn.recv(64).decode(errors="replace").strip()
                    if not cmd:
                        continue                      # just a check (another client asking "anyone here?")
                    if cmd in ("mute", "unmute", "toggle", "ptt"):
                        self.control.put(cmd)
                        conn.sendall(b"ok\n")
                    elif cmd == "status":
                        conn.sendall(f"{'muted' if self.muted else self.state} mode={self.mode}\n".encode())
                    else:
                        conn.sendall(b"unknown command\n")
            except OSError:
                pass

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

    def _rms(self, frame) -> float:
        return float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))

    def _cancel_turn(self):
        if self.turn is not None:
            self.turn.cancel.set()
            self.turn = None
        self.player.stop()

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
                self._cancel_turn()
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
                            device=os.environ.get("JARVIS_INPUT_DEVICE") or self.cfg.get("input_device"),
                            callback=self._on_audio):
            while True:
                self._step(self.frames.get())

    def _step(self, frame):
        self._check_silence(frame)
        if self._handle_control() == "ptt":
            self._cancel_turn()
            self._listen("ptt", None)
            return
        if self.muted:
            return                                    # dropped unread
        score = self.wake.score(frame) if self.wake else 0.0
        fired = self.wake is not None and score >= self.wake.threshold
        now = time.monotonic()

        if self.turn is not None:                     # thinking or speaking
            if fired:                                 # "hey Jarvis" while busy = interrupt
                self._cancel_turn()
                self._listen("interrupt", score)
            elif self.turn.done.is_set() and not self.player.playing:
                expects = self.turn.expects_reply
                self.turn = None
                self.player.stop()                    # close the finished stream
                self._open_follow_up(expects)
            return

        if self.state == "listening":                 # follow-up window: no wake word needed
            if fired:
                self._listen("wake", score)
            elif now > self.listen_until:
                self._set_state("idle")
            elif now >= self.listen_from:
                self.recent.append(frame)
                loud = self._rms(frame) > max(self.noise * 3, 300)
                self.loud_run = self.loud_run + 1 if loud else 0
                if self.loud_run >= 2:                # ~160 ms of voice: you're talking
                    self._listen("followup", None, start=list(self.recent))
            return

        rms = self._rms(frame)
        if rms < self.noise * 3:
            self.noise = 0.95 * self.noise + 0.05 * max(rms, 10)
        if fired:
            self._listen("wake", score)

    def _open_follow_up(self, expects_reply: bool):
        window = self.follow_up_question_s if expects_reply else self.follow_up_s
        if window <= 0 or self.muted:
            self._set_state("muted" if self.muted else "idle")
            return
        now = time.monotonic()
        self.listen_until, self.listen_from = now + window, now + 0.3
        self.recent.clear()
        self.loud_run = 0
        if self.wake:
            self.wake.reset()
        self._set_state("listening")

    def _record(self, start: list | None = None) -> np.ndarray:
        """Collect frames until silence after speech, no speech, or the hard limit.
        start = frames already heard (a follow-up that began without a chime)."""
        self._set_state("recording")
        if start:
            got, heard = list(start), True
        else:
            self._drain()
            self._beep(up=True)
            got, heard = [], False
        skip = 0 if start else 3                      # the first frames hold the chime
        threshold = max(self.noise * 3, 300)
        quiet = 0
        while len(got) < self.max_frames:
            frame = self.frames.get()
            if self._handle_control() is not None or self.muted:
                break
            got.append(frame)
            if len(got) <= skip:
                continue
            loud = self._rms(frame) > threshold
            heard |= loud
            quiet = 0 if loud else quiet + 1
            if heard and quiet >= self.silence_frames:
                break
            if not heard and len(got) >= self.no_speech_frames:
                break
        return np.concatenate(got) if got and heard else np.zeros(0, np.int16)

    def _listen(self, trigger: str, score, start: list | None = None):
        entry = {"ts": datetime.now().isoformat(timespec="seconds"), "trigger": trigger,
                 "wake_score": round(float(score), 2) if score is not None else None}
        audio = self._record(start)
        end_of_speech = time.monotonic()
        if self.wake:
            self.wake.reset()
        entry["audio_s"] = round(len(audio) / RATE, 1)
        self._set_state("thinking")
        text = self.stt.transcribe(audio) if len(audio) else ""
        entry["stt_ms"] = int((time.monotonic() - end_of_speech) * 1000)
        entry["transcript"] = text
        if not text or is_goodbye(text):
            entry["sent"] = False
            entry["goodbye"] = bool(text)
            self._log(entry)
            print("  (goodbye)" if text else "  (heard nothing)", flush=True)
            if text:
                self._beep(up=False)
            self._drain()
            self._set_state("muted" if self.muted else "idle")
            return
        print(f"  you: {text}", flush=True)
        self._drain()
        self.turn = Turn()
        threading.Thread(target=self._respond, args=(text, entry, self.turn, end_of_speech),
                         daemon=True).start()

    def _respond(self, text: str, entry: dict, turn: Turn, end_of_speech: float):
        """Worker: get the reply as it streams and speak it sentence by sentence."""
        sentences = Sentences()
        opened = False
        t0 = time.monotonic()

        def speak(sentence: str):
            nonlocal opened
            if turn.cancel.is_set():
                return
            t = time.monotonic()
            audio = self.tts.synth(sentence)
            entry["tts_ms"] = entry.get("tts_ms", 0) + int((time.monotonic() - t) * 1000)
            if turn.cancel.is_set() or not len(audio):
                return
            if not opened:
                self.player.open(self.tts.rate)
                opened = True
                entry["first_audio_ms"] = int((time.monotonic() - end_of_speech) * 1000)
                self._set_state("speaking")
            self.player.feed(audio)

        def on_delta(piece: str):
            if "brain_first_ms" not in entry:
                entry["brain_first_ms"] = int((time.monotonic() - t0) * 1000)
            for s in sentences.feed(piece):
                speak(s)

        try:
            if self.echo:
                entry["sent"] = False
                reply = f"You said: {text}"
                for word in reply.split(" "):
                    on_delta(word + " ")
                expects = False
            else:
                entry["sent"] = True                  # the transcript is what leaves this machine
                try:
                    reply, expects = self.brain.ask_stream(text, on_delta)
                except Exception as e:
                    log.warning("brain unreachable: %s", e)
                    reply, expects = "I can't reach my brain right now.", False
                    if not opened:
                        on_delta(reply)
            for s in sentences.flush():
                speak(s)
            entry["brain_ms"] = int((time.monotonic() - t0) * 1000)
            entry["reply"] = reply
            entry["interrupted"] = turn.cancel.is_set()
            turn.expects_reply = expects
            if not turn.cancel.is_set():
                print(f"  jarvis: {reply}", flush=True)
                print(f"  ({entry['stt_ms']} ms stt, first audio {entry.get('first_audio_ms', '-')} ms after you "
                      f"stopped, {entry['brain_ms']} ms brain total)", flush=True)
            self._log(entry)
        except Exception:
            log.exception("reply failed")
        finally:
            if opened:
                self.player.finish()
            turn.done.set()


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
            client._cancel_turn()
        SOCKET_PATH.unlink(missing_ok=True)
        STATE_PATH.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
