"""Offline check of the voice engines with a synthetic voice: no mic, no brain.

Piper says "Hey Jarvis" + a command; openWakeWord must fire and
faster-whisper must hear the command back. Prints the delays.

Run: uv run python -m tests.test_voice_engines [voice] [stt_model]
"""
import sys
import time

import numpy as np

from client.engines import FRAME, RATE, SpeechToText, TextToSpeech, WakeWord, to_16k
from brain.config import CONFIG

cfg = dict(CONFIG["voice"])
if len(sys.argv) > 1:
    cfg["tts_voice"] = sys.argv[1]
if len(sys.argv) > 2:
    cfg["stt_model"] = sys.argv[2]

tts = TextToSpeech(cfg)
wake = WakeWord(cfg)
stt = SpeechToText(cfg)
silence = np.zeros(RATE // 2, np.int16)

# wake word
t = time.monotonic()
hey = to_16k(tts.synth("Hey Jarvis."), tts.rate)
print(f"tts 'hey jarvis': {(time.monotonic() - t) * 1000:.0f} ms")
audio = np.concatenate([silence, hey, silence, silence])
best = 0.0
for i in range(0, len(audio) - FRAME + 1, FRAME):
    best = max(best, wake.score(audio[i:i + FRAME]))
print(f"wake score {best:.2f} (threshold {wake.threshold})")
assert best >= wake.threshold, "wake word did not fire on a synthetic 'hey jarvis'"

# silence must not wake it
wake.reset()
quiet = max(wake.score(np.zeros(FRAME, np.int16)) for _ in range(40))
assert quiet < wake.threshold, quiet
print("no wake on silence OK")

# speech to text
for sentence in ("What time is it?", "Remember that my bike lock code is in the blue drawer."):
    t = time.monotonic()
    speech = to_16k(tts.synth(sentence), tts.rate)
    t_tts = time.monotonic() - t
    t = time.monotonic()
    text = stt.transcribe(np.concatenate([silence, speech, silence]))
    t_stt = time.monotonic() - t
    print(f"stt {t_stt * 1000:.0f} ms (audio {len(speech) / RATE:.1f}s, tts {t_tts * 1000:.0f} ms): {text!r}")
    words = {w.strip(".,?!").lower() for w in text.split()}
    assert {"time"} <= words or {"blue", "lock"} <= words, text

print("ALL OK")
