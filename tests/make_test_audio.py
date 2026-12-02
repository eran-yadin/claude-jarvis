"""Write the synthetic clips the voice loop test plays into a virtual mic."""
import sys
import wave

import numpy as np

from brain.config import CONFIG
from client.engines import TextToSpeech, to_16k

out = sys.argv[1]
voice = sys.argv[2] if len(sys.argv) > 2 else CONFIG["voice"]["tts_voice"]
tts = TextToSpeech(dict(CONFIG["voice"], tts_voice=voice))


def sil(s):
    return np.zeros(int(16000 * s), np.int16)


def say(text):
    return to_16k(tts.synth(text), tts.rate)


def save(name, parts):
    with wave.open(f"{out}/{name}.wav", "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(np.concatenate(parts).tobytes())


save("time", [sil(1), say("Hey Jarvis."), sil(0.6), say("What time is it?"), sil(3)])
save("long", [sil(0.5), say("Hey Jarvis."), sil(0.6),
              say("Tell me a long story about the history of the steam engine and the industrial revolution in England."), sil(2)])
save("noise", [sil(0.5), say("The weather will be sunny with a light breeze this afternoon."), sil(2)])
save("followup", [sil(0.3), say("And what about tomorrow morning?"), sil(2)])
save("thanks", [sil(0.3), say("Thanks, that's all."), sil(2)])
# speech with bursty background noise (typing / chairs / bags: loud clicks, not voices) and
# 6 s of it after the words: the recording must end ~0.6 s after you stop, not run to the 15 s limit
_rng = np.random.default_rng(0)
_clip = np.concatenate([sil(0.5), say("Hey Jarvis."), sil(0.6), say("What's going on? Everything good?"), sil(6)])
_noise = _rng.normal(0, 60, len(_clip))
for _start in np.cumsum(_rng.integers(1600, 4800, 200)):       # a click every 0.1-0.3 s
    if _start + 320 < len(_clip):
        _noise[_start:_start + 320] += _rng.normal(0, 2500, 320)
save("noisy", [np.clip(_clip + _noise, -32768, 32767).astype(np.int16)])
