"""The three local voice engines: wake word, speech-to-text, text-to-speech.

Everything here runs on this machine. Audio is numpy arrays in RAM: nothing
is written to disk and nothing leaves the machine.

Audio format everywhere: 16 kHz mono int16, in 80 ms frames (1280 samples),
which is what openWakeWord expects.
"""
import logging
import re
import time
from pathlib import Path

import numpy as np
from scipy.signal import resample_poly

log = logging.getLogger("jarvis.engines")

RATE = 16000
FRAME = 1280            # 80 ms at 16 kHz


def models_dir(cfg: dict) -> Path:
    return Path(cfg.get("models_dir", "~/.local/share/jarvis/models")).expanduser()


def to_16k(audio: np.ndarray, rate: int) -> np.ndarray:
    """Any-rate float or int16 mono -> 16 kHz int16."""
    if audio.dtype != np.float32:
        audio = audio.astype(np.float32) / 32768.0
    if rate != RATE:
        g = np.gcd(rate, RATE)
        audio = resample_poly(audio, RATE // g, rate // g)
    return (np.clip(audio, -1, 1) * 32767).astype(np.int16)


class WakeWord:
    def __init__(self, cfg: dict):
        from openwakeword.model import Model
        d = models_dir(cfg) / "wakeword"
        name = cfg.get("wake_word", "hey_jarvis")
        matches = sorted(d.glob(f"{name}*.onnx"))
        if not matches:
            raise FileNotFoundError(f"no wake word model {name}*.onnx in {d} - run: python -m client.setup_models")
        self.model = Model(
            wakeword_models=[str(matches[-1])],
            inference_framework="onnx",
            melspec_model_path=str(d / "melspectrogram.onnx"),
            embedding_model_path=str(d / "embedding_model.onnx"),
        )
        self.threshold = float(cfg.get("wake_threshold", 0.5))

    def score(self, frame: np.ndarray) -> float:
        """Feed one 80 ms frame, get the wake score 0..1."""
        return max(self.model.predict(frame).values())

    def reset(self):
        self.model.reset()


class VoiceDetector:
    """Is someone talking right now? Silero VAD (shipped inside faster-whisper), not loudness,
    so steady background noise (a library, a fan) doesn't count as speech.

    Feed 80 ms frames; it looks at the last ~0.5 s so each call has context."""
    WINDOW = 512 * 16                                  # 0.51 s, a multiple of silero's 512-sample chunk

    def __init__(self, threshold: float = 0.5):
        from faster_whisper.vad import get_vad_model
        self.model = get_vad_model()
        self.threshold = threshold
        self.buf = np.zeros(self.WINDOW, np.float32)

    def prob(self, frame: np.ndarray) -> float:
        x = frame.astype(np.float32) / 32768.0
        self.buf = np.concatenate([self.buf[len(x):], x])
        out = np.asarray(self.model(self.buf)).reshape(-1)
        return float(out[-3:].max())                   # the last ~96 ms = this frame

    def is_speech(self, frame: np.ndarray) -> bool:
        return self.prob(frame) >= self.threshold

    def reset(self):
        self.buf[:] = 0


class SpeechToText:
    def __init__(self, cfg: dict):
        from faster_whisper import WhisperModel
        name = cfg.get("stt_model", "small.en")
        t = time.monotonic()
        self.model = WhisperModel(name, device=cfg.get("stt_device", "cpu"),
                                  compute_type=cfg.get("stt_compute", "int8"),
                                  download_root=str(models_dir(cfg) / "whisper"))
        log.info("whisper %s loaded in %.1fs", name, time.monotonic() - t)

    def transcribe(self, audio16k: np.ndarray) -> str:
        audio = audio16k.astype(np.float32) / 32768.0
        segments, _ = self.model.transcribe(audio, language="en", beam_size=1,
                                            vad_filter=True, condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segments).strip()


KOKORO_FILES = {   # github.com/thewh1teagle/kokoro-onnx release model-files-v1.0, pinned by hash
    "kokoro-v1.0.onnx": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
KOKORO_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"


def is_kokoro(voice: str) -> bool:
    """Kokoro voices look like 'bm_daniel'; piper voices like 'en_GB-alan-medium'."""
    return re.fullmatch(r"[a-z]{2}_[a-z]+", voice) is not None


class TextToSpeech:
    """Local text-to-speech. The voice name picks the engine:
    kokoro ('bm_daniel': natural, ~0.4x real time on the laptop CPU) or
    piper ('en_GB-alan-medium': robotic but ~20x faster). If the chosen voice can't
    load, it falls back to tts_fallback_voice so Jarvis never goes mute."""
    def __init__(self, cfg: dict):
        name = cfg.get("tts_voice", "bm_daniel")
        try:
            self._load(cfg, name)
        except Exception as e:
            fallback = cfg.get("tts_fallback_voice", "en_GB-alan-medium")
            if fallback == name:
                raise
            log.warning("voice %s failed (%s), using %s", name, e, fallback)
            print(f"  WARNING: voice {name} failed to load ({e}); using {fallback}", flush=True)
            self._load(cfg, fallback)

    def _load(self, cfg: dict, name: str):
        self.name = name
        self.speed = float(cfg.get("tts_speed", 1.0))
        if is_kokoro(name):
            from kokoro_onnx import Kokoro
            d = models_dir(cfg) / "kokoro"
            missing = [f for f in KOKORO_FILES if not (d / f).exists()]
            if missing:
                raise FileNotFoundError(f"no kokoro model in {d} - run: python -m client.setup_models")
            self.kokoro = Kokoro(str(d / "kokoro-v1.0.onnx"), str(d / "voices-v1.0.bin"))
            self.lang = "en-gb" if name[0] == "b" else "en-us"
            self.rate = 24000
            self.kokoro.create("Ready.", voice=name, speed=self.speed, lang=self.lang)   # warm up + check the voice
        else:
            from piper import PiperVoice
            path = models_dir(cfg) / "piper" / f"{name}.onnx"
            if not path.exists():
                raise FileNotFoundError(f"no piper voice {path} - run: python -m client.setup_models")
            self.kokoro = None
            self.voice = PiperVoice.load(str(path))
            self.rate = self.voice.config.sample_rate

    def synth(self, text: str) -> np.ndarray:
        """Text -> float32 mono at self.rate."""
        if self.kokoro is not None:
            audio, _ = self.kokoro.create(text, voice=self.name, speed=self.speed, lang=self.lang)
            return np.asarray(audio, dtype=np.float32)
        chunks = [c.audio_float_array for c in self.voice.synthesize(text)]
        return np.concatenate(chunks).astype(np.float32) if chunks else np.zeros(0, np.float32)


def chime(rate: int, up: bool = True) -> np.ndarray:
    """Two short soft tones: rising = listening, falling = done/muted."""
    notes = (660, 990) if up else (990, 660)
    out = []
    for f in notes:
        t = np.arange(int(rate * 0.09)) / rate
        env = np.minimum(1, np.minimum(t, t[::-1]) * 60)      # 16 ms fade in/out
        out.append(0.25 * np.sin(2 * np.pi * f * t) * env)
    return np.concatenate(out).astype(np.float32)
