"""The voice: reads data/voice.json, loads the model and turns text into speech, chunk by chunk.

data/voice.json is written by voice.py:
    {"mode": "clone" | "trained" | "builtin", "model": "models/...", "speakers": {NAME: {...}, ...}}
Speakers: "narrator" (required), "narrator_<mood>" (optional mood voices, see paths.MOODS) and first names of
characters who should speak their own lines (optional). Each has "gain_db", its measured level correction, and
    clone:            "audio" and "text": the recording that is imitated and what is said in it
    trained, builtin: "name": the speaker's name inside the model

The model is Qwen3-TTS 0.6B, run by faster-qwen3-tts with its frame loop replaced by fast_decode.py.
"""
import json
import os
import re
import threading
import time

import numpy as np

import paths
import textsplit

RATE = 24000
PIECE_PAUSE = 0.35   # s of silence between the pieces of a long line; the model adds ~0.1 s
LEVEL_PROBE = 1.3    # s of a piece measured before its level is matched to the line so far
LEVEL_LEAD = 2.0     # ...but only while generation is this many s of audio ahead of playback

_QUOTE = re.compile(r'["\u201c\u201d]')


def load_voice(path=None):
    path = path or paths.VOICE
    if not os.path.exists(path):
        raise RuntimeError("no voice chosen yet: run voice.cmd in the narrator's folder")
    with open(path, encoding="utf-8") as f:
        v = json.load(f)
    if "narrator" not in v.get("speakers", {}):
        raise RuntimeError(f"{path} has no narrator voice: run voice.cmd again")
    return v


def split_speech(text):
    """'Narration "speech" narration' -> [(False, 'Narration'), (True, 'speech'), (False, 'narration')].
    A short quote inside a sentence (<= 3 words right after a word, e.g. 'a real "expert" this time') is not
    speech: it stays in the narrator's sentence, quote marks and all.
    Unbalanced quotes -> None (the whole line stays with the narrator)."""
    marks = [m.start() for m in _QUOTE.finditer(text)]
    if not marks or len(marks) % 2:
        return None
    parts, pos = [], 0

    def add(speech, t):
        t = t.strip()
        if not t:
            return
        if parts and parts[-1][0] == speech and not speech:
            parts[-1] = (False, parts[-1][1] + " " + t)      # one continuous narrator sentence
        else:
            parts.append((speech, t))

    for a, b in zip(marks[0::2], marks[1::2]):
        before = text[pos:a]
        sp = text[a + 1:b].strip()
        inline = len(sp.split()) <= 3 and before.rstrip()[-1:].isalpha()
        if inline:
            add(False, before + text[a:b + 1])
        else:
            add(False, before)
            add(True, sp)
        pos = b + 1
    add(False, text[pos:])
    return [(sp, t) for sp, t in parts if re.search(r"\w", t)]


def speech_frames(a, sr=RATE):
    """Energy of the 20 ms frames of `a` that hold speech (louder than -45 dBFS)."""
    f = int(sr * 0.02)
    n = len(a) // f
    if n == 0:
        return np.zeros(0)
    e = (a[:n * f].reshape(n, f) ** 2).mean(axis=1)
    return e[e > 10 ** (-45 / 10)]


def _add_energy(acc, a):
    e = speech_frames(a)
    acc[0] += float(e.sum())
    acc[1] += len(e)


def _piece_gain(a, played):
    e = speech_frames(a)
    if played[1] < 25 or len(e) < 10:      # under 0.5 s / 0.2 s of speech to compare: leave it
        return 1.0
    diff = 10 * np.log10(played[0] / played[1]) - 10 * np.log10(e.mean())
    if abs(diff) <= 1.5:
        return 1.0
    return 10 ** (max(-4.0, min(4.0, diff)) / 20)


class Speech:
    def __init__(self, voice=None, log=print, decode="fast", max_steps=1024, chunk=8):
        self.voice = voice or load_voice()
        self.log, self.decode, self.max_steps, self.chunk = log, decode, max_steps, chunk
        self.model = None
        self.cancel = threading.Event()    # of the line being spoken
        self.set_speakers(self.voice["speakers"])

    def set_speakers(self, speakers):
        self.speakers = speakers
        self.gain = {n: 10 ** (float(s.get("gain_db", 0.0)) / 20) for n, s in speakers.items()}
        self.moods = [m for m in paths.MOODS if "narrator_" + m in speakers]
        self.characters = sorted(n for n in speakers if n != "narrator" and not n.startswith("narrator_"))

    def load(self):
        paths.quiet_libraries()
        from faster_qwen3_tts import FasterQwen3TTS
        folder = os.path.join(paths.ROOT, self.voice["model"])
        if not os.path.exists(os.path.join(folder, "model.safetensors")):
            raise RuntimeError(f"{folder} is missing: run voice.cmd again")
        t0 = time.time()
        self.model = FasterQwen3TTS.from_pretrained(folder, local_files_only=True)
        if self.decode == "fast":
            try:
                import fast_decode
                fast_decode.install(self.model, self.max_steps, should_stop=lambda: self.cancel.is_set(), log=self.log)
            except Exception as e:   # noqa: BLE001 -- slower, but it always works
                self.log(f"decoding: the one-graph loop failed ({e!r}); using the library's")
        self.log(f"voice: {self.voice['mode']}, {self.voice['model']}, loaded in {time.time() - t0:.1f} s")

    def resolve_character(self, who):
        """The mod's speaker string ("Display name|BlueprintName") -> a character with a voice, or None."""
        if not who or not self.characters:
            return None
        for tok in re.findall(r"[a-z]+", who.lower()):
            if tok in self.characters:
                return tok
        return None

    def _generate(self, piece, speaker):
        s = self.speakers[speaker]
        if self.voice["mode"] == "clone":
            return self.model.generate_voice_clone_streaming(
                text=piece, language="English", ref_audio=os.path.join(paths.ROOT, s["audio"]), ref_text=s["text"],
                chunk_size=self.chunk)
        # A trained voice has only seen prompts without a language token, which is what "Auto" sends.
        return self.model.generate_custom_voice_streaming(
            text=piece, speaker=s["name"], language="English" if self.voice["mode"] == "builtin" else "Auto",
            chunk_size=self.chunk)

    def say(self, text, mood=None, character=None):
        """One line. Yields (samples, timing or None). Narration in the narrator's voice (with the line's
        mood); with a character, the quoted speech in that character's voice."""
        narrator = f"narrator_{mood}" if mood in self.moods else "narrator"
        parts = split_speech(text) if character in self.characters else None
        if not parts or not any(sp for sp, _ in parts):
            parts = [(False, text)]
        for i, (speech, txt) in enumerate(parts):
            if i:
                yield np.zeros(int(PIECE_PAUSE * RATE), dtype=np.float32), None
            who = character if speech else narrator
            g = self.gain[who]
            for a, timing in self.read(txt, who):
                yield a * g, timing

    def read(self, text, speaker):
        """One speaker, one piece (a few sentences) at a time; see textsplit.py.

        Pieces are generated separately, so one can come out several dB louder or quieter than the one
        before. Each piece after the first is held back until LEVEL_PROBE seconds of it exist, then gets one
        fixed gain that brings it to the level played so far in this line (only past a 1.5 dB difference, at
        most 4 dB). The hold is used only while generation is at least LEVEL_LEAD s ahead of playback; with
        the game slowing the GPU it decides from the first chunk, so the player never waits."""
        pieces = textsplit.segments(text)
        played = [0.0, 0]     # energy sum and frame count of the speech played so far in this line
        sent_s, t_first = 0.0, None
        for i, piece in enumerate(pieces):
            if self.cancel.is_set():
                return
            if i:
                sent_s += PIECE_PAUSE
                yield np.zeros(int(PIECE_PAUSE * RATE), dtype=np.float32), None
            g = self._generate(piece, speaker)
            try:
                gain = 1.0 if i == 0 else None
                held, held_s = [], 0.0
                for chunk, sr, timing in g:
                    if self.cancel.is_set():     # also while a piece is held back and nothing is yielded
                        return
                    a = np.asarray(chunk, dtype=np.float32).reshape(-1)
                    if gain is None:
                        held.append(a)
                        held_s += len(a) / sr
                        lead = sent_s - (time.time() - t_first) if t_first else 0.0
                        if held_s < (LEVEL_PROBE if lead > LEVEL_LEAD else 0.5):
                            continue
                        gain = _piece_gain(np.concatenate(held), played)
                        for h in held:
                            _add_energy(played, h * gain)
                            sent_s += len(h) / sr
                            yield h * gain, None
                        held = []
                        continue
                    _add_energy(played, a * gain)
                    if t_first is None:
                        t_first = time.time()
                    sent_s += len(a) / sr
                    yield a * gain, timing
                if held:      # a piece shorter than the probe
                    gain = _piece_gain(np.concatenate(held), played)
                    for h in held:
                        _add_energy(played, h * gain)
                        sent_s += len(h) / sr
                        yield h * gain, None
            finally:
                g.close()

    def whole(self, text, mood=None, character=None):
        """A finished line as one array (samples, calibration)."""
        return np.concatenate([a for a, _ in self.say(text, mood, character)] or [np.zeros(1, dtype=np.float32)])


# Written for this mod; they are not lines from the game.
TEST_LINES = [
    "The bridge falls quiet as you enter. Somewhere below, the great engines turn over once, and hold.",
    "\"You came back,\" the old woman says, without looking up from her work. \"Few people do.\"",
    "Rust and candle smoke hang in the air. At the far end of the hall, a single lamp is still burning.",
]
LEVEL = -25.0        # dB, speech frames only; every speaker is brought to this level


def calibrate(speech, seed=100):
    """Measure how loud each speaker comes out and set its gain_db, so all are equally loud."""
    import torch
    for name in speech.speakers:
        levels = []
        for i, line in enumerate(TEST_LINES):
            torch.manual_seed(seed + i)
            e = speech_frames(np.concatenate([a for a, _ in speech.read(line, name)] or [np.zeros(1)]))
            if len(e):
                levels.append(10 * np.log10(e.mean()))
        if levels:
            speech.speakers[name]["gain_db"] = round(max(-12.0, min(12.0, LEVEL - float(np.median(levels)))), 1)
    speech.set_speakers(speech.speakers)
