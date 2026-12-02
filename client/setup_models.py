"""Download the local voice models into models_dir (default ~/.local/share/jarvis/models).

Run once per client machine: uv run python -m client.setup_models
About 300 MB with the defaults (base.en + one voice); small.en adds ~500 MB.
"""
import subprocess
import sys

from brain.config import CONFIG

from .engines import models_dir


def main():
    cfg = CONFIG["voice"]
    d = models_dir(cfg)
    (d / "wakeword").mkdir(parents=True, exist_ok=True)
    (d / "piper").mkdir(parents=True, exist_ok=True)

    import openwakeword.utils
    print("wake word:", cfg.get("wake_word", "hey_jarvis"))
    openwakeword.utils.download_models([cfg.get("wake_word", "hey_jarvis")], target_directory=str(d / "wakeword"))

    voice = cfg.get("tts_voice", "en_GB-alan-medium")
    print("piper voice:", voice)
    subprocess.run([sys.executable, "-m", "piper.download_voices", "--download-dir", str(d / "piper"), voice], check=True)

    from faster_whisper import WhisperModel
    name = cfg.get("stt_model", "base.en")
    print("whisper:", name)
    WhisperModel(name, device="cpu", compute_type="int8", download_root=str(d / "whisper"))
    print("models ready in", d)


if __name__ == "__main__":
    main()
