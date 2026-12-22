# Third-party software

## In this repository

| File | From | Licence |
|---|---|---|
| `server/qwen_dataset.py` | [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) `finetuning/dataset.py`, unchanged. Copyright 2026 The Alibaba Qwen team | Apache-2.0 ([text](LICENSES/Apache-2.0.txt)) |
| `server/train.py` | based on `finetuning/sft_12hz.py` from the same project; the changes are listed in the file | Apache-2.0 |
| `server/fast_decode.py` | follows the frame loop of [faster-qwen3-tts](https://github.com/andimarafioti/faster-qwen3-tts) 0.5.4 by Andres Marafioti | MIT |

## Downloaded by setup or voice.cmd, not included here

| What | Licence |
|---|---|
| [Qwen3-TTS 0.6B Base](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base) and [CustomVoice](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice) | Apache-2.0 |
| [Whisper large-v3-turbo](https://huggingface.co/openai/whisper-large-v3-turbo), only for recordings without a transcript | MIT |
| [emotion-english-distilroberta-base](https://huggingface.co/j-hartmann/emotion-english-distilroberta-base) by Jochen Hartmann, only for moods | none stated on its page |
| [uv](https://github.com/astral-sh/uv), Python, PyTorch, faster-qwen3-tts, qwen-tts-hf, transformers and the other packages in `server/requirements.txt` | their own |
