"""Where everything lives. The whole install is one folder; nothing is written outside it except the
mod itself (three small files in the game's UnityModManager folder)."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")          # line list, chosen voice, logs, samples (made on this PC)
VOICES = os.path.join(ROOT, "voices")      # your recordings
MODELS = os.path.join(ROOT, "models")      # downloaded and trained models
CACHE = os.path.join(ROOT, ".cache")
LOGS = os.path.join(DATA, "logs")

LINES = os.path.join(DATA, "lines.jsonl")
VOICE = os.path.join(DATA, "voice.json")

BASE_MODEL = os.path.join(MODELS, "Qwen3-TTS-12Hz-0.6B-Base")              # clones and trains
BUILTIN_MODEL = os.path.join(MODELS, "Qwen3-TTS-12Hz-0.6B-CustomVoice")    # Qwen's own voices
WHISPER_MODEL = os.path.join(MODELS, "whisper-large-v3-turbo")             # writes missing transcripts
EMOTION_MODEL = os.path.join(MODELS, "emotion-english-distilroberta-base")
MOOD_MODEL = os.path.join(MODELS, "moods")                                 # made by train_moods.py

MOODS = ("rage", "menace", "disgust", "tense", "sad", "warm")

# repository, pinned revision, files to skip
DOWNLOADS = {
    BASE_MODEL: ("Qwen/Qwen3-TTS-12Hz-0.6B-Base", "5d83992436eae1d760afd27aff78a71d676296fc", None),
    BUILTIN_MODEL: ("Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice", "85e237c12c027371202489a0ec509ded67b5e4b5", None),
    WHISPER_MODEL: ("openai/whisper-large-v3-turbo", "41f01f3fe87f28c78e2fbf8b568835947dd65ed9", None),
    EMOTION_MODEL: ("j-hartmann/emotion-english-distilroberta-base", "0e1cd914e3d46199ed785853e12b57304e04178b",
                    ["*.h5", "training_args.bin"]),
}


def use_local_cache(offline=True):
    """Keep every cache inside the install folder, and stay offline unless something must be downloaded.
    Call before importing torch, transformers or huggingface_hub."""
    tmp = os.path.join(CACHE, "tmp")
    os.makedirs(tmp, exist_ok=True)
    for k, v in {"HF_HOME": os.path.join(CACHE, "huggingface"), "TORCH_HOME": os.path.join(CACHE, "torch"),
                 "NUMBA_CACHE_DIR": os.path.join(CACHE, "numba"), "XDG_CACHE_HOME": CACHE, "TMP": tmp, "TEMP": tmp,
                 "HF_HUB_DISABLE_TELEMETRY": "1", "PYTHONUTF8": "1"}.items():
        os.environ[k] = v
    os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
    os.environ.setdefault("HF_HUB_VERBOSITY", "error")          # no advice about accounts: none is needed
    if offline:
        os.environ["HF_HUB_OFFLINE"] = "1"


def quiet_libraries():
    """Hide what the speech libraries print on import (they look for SoX, which nothing here needs) and the
    progress bars of loading a model."""
    import logging
    for name in ("sox", "faster_qwen3_tts", "faster_qwen3_tts.model"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    keep = os.dup(1), os.dup(2)
    null = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(null, 1)
        os.dup2(null, 2)
        import sox  # noqa: F401
        import faster_qwen3_tts  # noqa: F401
    except ImportError:
        pass
    finally:
        os.dup2(keep[0], 1)
        os.dup2(keep[1], 2)
        for fd in (*keep, null):
            os.close(fd)
    from transformers.utils import logging as tlog
    tlog.disable_progress_bar()


def fetch(folder):
    """Download a model into its folder unless it is already there. Returns the folder."""
    done = os.path.join(folder, ".complete")
    if os.path.exists(done):
        return folder
    repo, revision, skip = DOWNLOADS[folder]
    print(f"Downloading {repo} ...", flush=True)
    was = os.environ.pop("HF_HUB_OFFLINE", None)
    try:
        import huggingface_hub
        import huggingface_hub.constants as constants
        constants.HF_HUB_OFFLINE = False
        huggingface_hub.snapshot_download(repo, revision=revision, local_dir=folder, ignore_patterns=skip)
    finally:
        if was is not None:
            os.environ["HF_HUB_OFFLINE"] = was
            constants.HF_HUB_OFFLINE = True
    open(done, "w").close()
    return folder


def game_running():
    import subprocess
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq WH40KRT.exe", "/NH"], capture_output=True, text=True)
    return "WH40KRT.exe" in r.stdout
