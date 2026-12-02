"""Download the local voice models into models_dir (default ~/.local/share/jarvis/models).

Run once per client machine: uv run python -m client.setup_models
About 650 MB with the defaults (base.en, kokoro + a piper fallback voice); small.en adds ~500 MB.
"""
import hashlib
import subprocess
import sys
import urllib.request

from brain.config import CONFIG

from .engines import KOKORO_FILES, KOKORO_URL, is_kokoro, models_dir


def get_kokoro(d):
    """Kokoro model (~350 MB) from its GitHub release, checked against the pinned hashes."""
    d.mkdir(parents=True, exist_ok=True)
    for name, sha in KOKORO_FILES.items():
        path = d / name
        if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == sha:
            continue
        print("kokoro:", name)
        tmp = path.with_suffix(".part")
        urllib.request.urlretrieve(KOKORO_URL + name, tmp)
        if hashlib.sha256(tmp.read_bytes()).hexdigest() != sha:
            tmp.unlink()
            raise SystemExit(f"{name}: download does not match the pinned hash, not using it")
        tmp.rename(path)


def main():
    cfg = CONFIG["voice"]
    d = models_dir(cfg)
    (d / "wakeword").mkdir(parents=True, exist_ok=True)
    (d / "piper").mkdir(parents=True, exist_ok=True)

    import openwakeword.utils
    print("wake word:", cfg.get("wake_word", "hey_jarvis"))
    openwakeword.utils.download_models([cfg.get("wake_word", "hey_jarvis")], target_directory=str(d / "wakeword"))

    for voice in dict.fromkeys([cfg.get("tts_voice", "bm_daniel"), cfg.get("tts_fallback_voice", "en_GB-alan-medium")]):
        if is_kokoro(voice):
            get_kokoro(d / "kokoro")
        else:
            print("piper voice:", voice)
            subprocess.run([sys.executable, "-m", "piper.download_voices", "--download-dir", str(d / "piper"), voice],
                           check=True)

    from faster_whisper import WhisperModel
    name = cfg.get("stt_model", "base.en")
    print("whisper:", name)
    WhisperModel(name, device="cpu", compute_type="int8", download_root=str(d / "whisper"))
    print("models ready in", d)


if __name__ == "__main__":
    main()
