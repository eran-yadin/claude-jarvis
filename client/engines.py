"""The three local voice engines: wake word, speech-to-text, text-to-speech.

Everything here runs on this machine. Audio is numpy arrays in RAM: nothing
is written to disk and nothing leaves the machine.

Audio format everywhere: 16 kHz mono int16, in 80 ms frames (1280 samples),
which is what openWakeWord expects.
"""
import logging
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


class TextToSpeech:
    def __init__(self, cfg: dict):
        from piper import PiperVoice
        name = cfg.get("tts_voice", "en_GB-alan-medium")
        path = models_dir(cfg) / "piper" / f"{name}.onnx"
        if not path.exists():
            raise FileNotFoundError(f"no piper voice {path} - run: python -m client.setup_models")
        self.voice = PiperVoice.load(str(path))
        self.rate = self.voice.config.sample_rate

    def synth(self, text: str) -> np.ndarray:
        """Text -> float32 mono at self.rate."""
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
