"""Turn the files in voices/<name>/ into clean clips with their text.

    voices/narrator/*.wav|mp3|flac|ogg       the narrator (any number of files, any length)
    voices/narrator/moods/rage.wav ...       optional, one per mood: rage, menace, disgust, tense, sad, warm
    voices/<first name>/*                    optional: a character who should speak their own lines

A transcript is a .txt file with the same name as the recording, or a line "file name|text" in a metadata.csv
beside it. Recordings without one are transcribed on this PC with Whisper. Recordings over 15 s are cut at
sentence ends, because the model learns and imitates short clips best.
"""
import difflib
import json
import os
import re

import numpy as np

import paths

AUDIO = (".wav", ".mp3", ".flac", ".ogg")
RATE = 24000
MAX_S, PIECE_S, MIN_S = 15.0, 14.0, 1.2


def speakers():
    """Folders in voices/ that hold recordings, narrator first."""
    if not os.path.isdir(paths.VOICES):
        return []
    names = [d for d in sorted(os.listdir(paths.VOICES)) if os.path.isdir(os.path.join(paths.VOICES, d)) and files(d)]
    return sorted(names, key=lambda n: (n.lower() != "narrator", n.lower()))


def files(name):
    folder = os.path.join(paths.VOICES, name)
    if not os.path.isdir(folder):
        return []
    return [os.path.join(folder, f) for f in sorted(os.listdir(folder)) if f.lower().endswith(AUDIO)]


def transcripts(folder):
    out = {}
    meta = os.path.join(folder, "metadata.csv")
    if os.path.exists(meta):
        with open(meta, encoding="utf-8-sig") as f:
            for ln in f:
                p = ln.rstrip("\n").split("|")
                if len(p) >= 2 and p[-1].strip():
                    out[os.path.splitext(p[0].strip())[0].lower()] = p[-1].strip()
    return out


def transcript(path, table):
    txt = os.path.splitext(path)[0] + ".txt"
    if os.path.exists(txt):
        with open(txt, encoding="utf-8-sig") as f:
            t = f.read().strip()
        if t:
            return " ".join(t.split())
    return table.get(os.path.splitext(os.path.basename(path))[0].lower())


class Listener:
    """Whisper large-v3-turbo, loaded only if a recording needs it."""

    def __init__(self):
        self.pipe = None

    def __call__(self, y):
        """-> (whole text, [(start s, end s, text), ...])"""
        if self.pipe is None:
            paths.fetch(paths.WHISPER_MODEL)
            paths.quiet_libraries()
            import torch
            from transformers import pipeline
            self.pipe = pipeline("automatic-speech-recognition", model=paths.WHISPER_MODEL, dtype=torch.float16, device="cuda:0")
        import librosa
        y16 = librosa.resample(y, orig_sr=RATE, target_sr=16000)
        r = self.pipe({"raw": y16, "sampling_rate": 16000}, return_timestamps=True, generate_kwargs={"language": "english", "task": "transcribe"})
        end = len(y) / RATE
        segs = [(c["timestamp"][0], min(c["timestamp"][1] or end, end), c["text"].strip()) for c in r.get("chunks", [])
                if c["timestamp"][0] is not None and c["text"].strip()]
        return r["text"].strip(), segs

    def close(self):
        if self.pipe is not None:
            import torch
            self.pipe = None
            torch.cuda.empty_cache()


def _norm(w):
    return re.sub(r"[^a-z0-9']", "", w.lower())


def _align(heard, written):
    """Map each boundary between heard words to a boundary between the transcript's words."""
    sm = difflib.SequenceMatcher(None, [_norm(w) for w in heard], [_norm(w) for w in written], autojunk=False)
    anchors = {(0, 0), (len(heard), len(written))}
    for b in sm.get_matching_blocks():
        for k in range(b.size):
            anchors |= {(b.a + k, b.b + k), (b.a + k + 1, b.b + k + 1)}
    anchors = sorted(anchors)
    out = []
    for i in range(len(heard) + 1):
        lo = max(a for a in anchors if a[0] <= i)
        hi = min(a for a in anchors if a[0] >= i)
        out.append(lo[1] if hi[0] == lo[0] else round(lo[1] + (hi[1] - lo[1]) * (i - lo[0]) / (hi[0] - lo[0])))
    return out


def _cut(y, segs, written):
    """[(samples, text)] of at most PIECE_S, cut where Whisper heard a sentence end."""
    groups, cur = [], []
    for i, (a, b, _) in enumerate(segs):
        if cur and b - segs[cur[0]][0] > PIECE_S:
            groups.append(cur)
            cur = []
        cur.append(i)
    if cur:
        groups.append(cur)
    words, first = [], []
    for _, _, t in segs:
        first.append(len(words))
        words += t.split()
    first.append(len(words))
    given = written.split() if written else None
    to_given = _align(words, given) if given else None
    for g in groups:
        a = max(segs[g[0] - 1][1] if g[0] else 0.0, segs[g[0]][0] - 0.08)
        b = min(segs[g[-1] + 1][0] if g[-1] + 1 < len(segs) else len(y) / RATE, segs[g[-1]][1] + 0.15)
        i, j = first[g[0]], first[g[-1] + 1]
        text = " ".join(given[to_given[i]:to_given[j]] if given else words[i:j])
        yield y[int(a * RATE):int(b * RATE)], text


def load(path):
    import librosa
    y, _ = librosa.load(path, sr=RATE, mono=True)
    y, _ = librosa.effects.trim(y, top_db=45)
    return y.astype(np.float32)


def usable(y, text):
    """Speech of a sane length whose text fits it (4-25 characters a second)."""
    s = len(y) / RATE
    return MIN_S <= s <= MAX_S and len(text) >= 4 and 4.0 <= len(text) / s <= 25.0


def clips(name, sub="", listen=None, log=print):
    """Clean 24 kHz clips of one voice in data/clips/<name>; -> [{audio, text, seconds, source}]."""
    import soundfile as sf
    folder = os.path.join(name, sub) if sub else name
    out_dir = os.path.join(paths.DATA, "clips", folder.lower())
    os.makedirs(out_dir, exist_ok=True)
    table = transcripts(os.path.join(paths.VOICES, folder))
    own = listen or Listener()
    rows, dropped, heard_n = [], 0, 0
    try:
        for path in files(folder):
            stem = os.path.splitext(os.path.basename(path))[0]
            stamp = f"{os.path.getsize(path)}-{int(os.path.getmtime(path))}"
            given = transcript(path, table)
            note = os.path.join(out_dir, stem + ".json")
            if os.path.exists(note):          # done before, and nothing changed since
                with open(note, encoding="utf-8") as f:
                    old = json.load(f)
                if old["stamp"] == stamp and old["given"] == given:
                    rows += old["rows"]
                    continue
            try:
                y = load(path)
            except Exception as e:   # noqa: BLE001
                log(f"  {os.path.basename(path)}: cannot be read ({e})")
                continue
            if given and len(y) / RATE <= MAX_S:
                parts = [(y, given)]
            else:
                text, segs = own(y)
                heard_n += 1
                parts = [(y, given or text)] if len(y) / RATE <= MAX_S else list(_cut(y, segs, given))
            mine = []
            for i, (a, text) in enumerate(parts):
                if not usable(a, text):
                    dropped += 1
                    continue
                wav = os.path.join(out_dir, f"{stem}-{i:03d}.wav" if len(parts) > 1 else f"{stem}.wav")
                sf.write(wav, a, RATE, subtype="PCM_16")
                mine.append({"audio": os.path.relpath(wav, paths.ROOT).replace("\\", "/"), "text": text,
                             "seconds": round(len(a) / RATE, 2), "source": stem})
            with open(note, "w", encoding="utf-8") as f:
                json.dump({"stamp": stamp, "given": given, "rows": mine}, f, ensure_ascii=False)
            rows += mine
    finally:
        if listen is None:
            own.close()
    log(f"  {folder}: {len(rows)} clips, {sum(r['seconds'] for r in rows) / 60:.1f} minutes"
        + (f", {heard_n} files transcribed by Whisper" if heard_n else "")
        + (f", {dropped} left out (too short, too long or the text does not fit)" if dropped else ""))
    return rows


def best_reference(rows, wanted=None):
    """The clips to imitate, best first: a file called "reference" (or the one asked for), else those
    closest to 10 s. Under 3 s there is too little voice to copy."""
    if wanted:
        got = [r for r in rows if r["source"].lower() == wanted.lower()
               or os.path.splitext(os.path.basename(r["audio"]))[0].lower() == wanted.lower()]
        if not got:
            raise SystemExit(f"No recording called {wanted!r}. There are: {', '.join(sorted({r['source'] for r in rows})[:30])}")
        rows = got
    named = [r for r in rows if r["source"].lower() == "reference"]
    pool = named or [r for r in rows if r["seconds"] >= 3.0] or rows
    return sorted(pool, key=lambda r: abs(r["seconds"] - 10.0))
