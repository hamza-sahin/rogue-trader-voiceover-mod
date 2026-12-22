"""Choose the narrator's voice. voice.cmd runs this.

  voice                     show the voice in use and the commands
  voice builtin [NAME]      one of the voices that come with the speech model (default: Ryan)
  voice clone [FILE]        imitate a recording from voices/narrator (default: the one of about 10 seconds)
  voice audition            read one passage with each of your recordings, to pick the best FILE for clone
  voice train [MINUTES]     train the model on all your recordings (needs a good hour of speech and 12 GB of
                            graphics memory; the default time depends on how much you have)
  voice use NAME            switch to a trained voice in models/
  voice moods               make the mood picker (done automatically when you have mood recordings)
  voice try ["TEXT"]        make sample files with the voice in use

Close the game first. See docs/VOICES.md.
"""
import json
import os
import re
import sys
import time

import paths

paths.use_local_cache()

BUILTIN = {"ryan": "Ryan", "aiden": "Aiden", "serena": "Serena", "vivian": "Vivian", "uncle_fu": "Uncle_Fu",
           "dylan": "Dylan", "eric": "Eric", "ono_anna": "Ono_Anna", "sohee": "Sohee"}
SAMPLES = os.path.join(paths.DATA, "samples")


def rel(p):
    return os.path.relpath(p, paths.ROOT).replace("\\", "/")


def save(voice):
    os.makedirs(paths.DATA, exist_ok=True)
    with open(paths.VOICE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(voice, f, ensure_ascii=False, indent=1)
    os.replace(paths.VOICE + ".tmp", paths.VOICE)


def need_gpu():
    if paths.game_running():
        sys.exit("Rogue Trader is running. Close it first: both need the graphics card.")
    import torch
    if not torch.cuda.is_available():
        sys.exit("No NVIDIA graphics card that PyTorch can use was found.")


def finish(voice, samples=True):
    """Load the voice, level its speakers, keep it, and make sample files."""
    import speech
    s = speech.Speech(voice)
    s.load()
    print("Measuring how loud each voice comes out ...", flush=True)
    speech.calibrate(s)
    voice["speakers"] = s.speakers
    save(voice)
    if samples:
        make_samples(s)
    return s


def make_samples(s, text=None):
    import soundfile as sf
    import speech
    os.makedirs(SAMPLES, exist_ok=True)
    jobs = [(f"sample_{i + 1}", t, None) for i, t in enumerate([text] if text else speech.TEST_LINES)]
    if not text:
        jobs += [(f"mood_{m}", speech.TEST_LINES[0], m) for m in s.moods]
    for name, t, mood in jobs:
        t0 = time.time()
        y = s.whole(t, mood)
        sf.write(os.path.join(SAMPLES, name + ".wav"), y, speech.RATE)
        print(f"  {name}.wav: {len(y) / speech.RATE:.1f} s of speech in {time.time() - t0:.1f} s", flush=True)
    for c in s.characters if not text else []:
        sf.write(os.path.join(SAMPLES, f"character_{c}.wav"), s.whole("\"I have waited a long time to say this.\"", None, c), speech.RATE)
        print(f"  character_{c}.wav", flush=True)
    print(f"Listen to them in {SAMPLES}")


def builtin(name="Ryan"):
    key = name.lower().replace(" ", "_")
    if key not in BUILTIN:
        sys.exit(f"No built-in voice called {name!r}. There are: {', '.join(BUILTIN.values())}")
    need_gpu()
    paths.fetch(paths.BUILTIN_MODEL)
    finish({"mode": "builtin", "model": rel(paths.BUILTIN_MODEL), "speakers": {"narrator": {"name": BUILTIN[key]}}})


def gather(narrator_only=False):
    """{speaker: clips} for every folder in voices/, moods as narrator_<mood>."""
    import recordings
    names = recordings.speakers()
    lower = [n.lower() for n in names]
    if "narrator" not in lower:
        sys.exit(f"Put at least one recording in {os.path.join(paths.VOICES, 'narrator')} first (see docs/VOICES.md).")
    print("Reading your recordings ...", flush=True)
    listen = recordings.Listener()
    out = {}
    try:
        for n in names[:1] if narrator_only else names:
            if n.lower() != "narrator" and not re.fullmatch(r"[a-z]+", n.lower()):
                print(f"  {n}: skipped, a character's folder is their first name in plain letters")
                continue
            rows = recordings.clips(n, listen=listen)
            if rows:
                out[n.lower()] = rows
        moods = [] if narrator_only else recordings.clips("narrator", "moods", listen) if recordings.files("narrator/moods") else []
    finally:
        listen.close()
    if "narrator" not in out:
        sys.exit("None of the narrator's recordings could be used: they need 1 to 15 seconds of clear speech, or more.")
    for m in paths.MOODS:
        got = [r for r in moods if r["source"].lower() == m]
        if got:
            out["narrator_" + m] = got
    return out


def moods_ready(speakers):
    if any(s.startswith("narrator_") for s in speakers) and not os.path.exists(os.path.join(paths.MOOD_MODEL, "config.json")):
        import train_moods
        train_moods.main()


def clone(wanted=None):
    import recordings
    need_gpu()
    found = gather()
    paths.fetch(paths.BASE_MODEL)
    speakers = {}
    for name, rows in found.items():
        r = recordings.best_reference(rows, wanted if name == "narrator" else None)[0]
        speakers[name] = {"audio": r["audio"], "text": r["text"]}
        print(f"  {name}: imitates {os.path.basename(r['audio'])} ({r['seconds']:.0f} s): {r['text'][:80]}")
    moods_ready(speakers)
    finish({"mode": "clone", "model": rel(paths.BASE_MODEL), "speakers": speakers})


def audition(limit=20):
    import soundfile as sf
    import recordings
    import speech
    need_gpu()
    rows = [r for r in recordings.best_reference(gather(narrator_only=True)["narrator"]) if r["seconds"] >= 3.0][:limit]
    paths.fetch(paths.BASE_MODEL)
    s = speech.Speech({"mode": "clone", "model": rel(paths.BASE_MODEL),
                       "speakers": {"narrator": {"audio": rows[0]["audio"], "text": rows[0]["text"]}}})
    s.load()
    out = os.path.join(SAMPLES, "audition")
    os.makedirs(out, exist_ok=True)
    for r in rows:
        s.set_speakers({"narrator": {"audio": r["audio"], "text": r["text"]}})
        speech.calibrate(s)
        stem = os.path.splitext(os.path.basename(r["audio"]))[0]
        sf.write(os.path.join(out, stem + ".wav"), s.whole(" ".join(speech.TEST_LINES)), speech.RATE)
        print(f"  {stem}.wav", flush=True)
    print(f"Listen to them in {out}\nThen run: voice clone NAME-OF-THE-BEST-ONE")


def train(minutes=None):
    import train as trainer
    need_gpu()
    found = gather()
    moods_ready(found)
    made = trainer.run(found, float(minutes) if minutes else None)
    import torch
    torch.cuda.empty_cache()
    for m in made[:-1]:                       # samples of every checkpoint, so you can choose by ear
        use(m)
    use(made[-1])
    print("Trained voices: " + ", ".join(made) + f"\nThe game uses {made[-1]}. If another one sounds better in "
          f"{SAMPLES}, run: voice use NAME")


def use(name):
    global SAMPLES
    folder = os.path.join(paths.MODELS, name)
    meta = os.path.join(folder, "speakers.json")
    if not os.path.exists(meta):
        have = [d for d in os.listdir(paths.MODELS) if os.path.exists(os.path.join(paths.MODELS, d, "speakers.json"))] \
            if os.path.isdir(paths.MODELS) else []
        sys.exit(f"No trained voice called {name!r}. There are: {', '.join(have) or 'none yet'}")
    need_gpu()
    with open(meta, encoding="utf-8") as f:
        speakers = {n: {"name": n} for n in json.load(f)}
    base, SAMPLES = SAMPLES, os.path.join(SAMPLES, name)
    s = finish({"mode": "trained", "model": rel(folder), "speakers": speakers})
    SAMPLES = base
    s.model = None
    import gc
    import torch
    gc.collect()
    torch.cuda.empty_cache()


def status():
    print(__doc__)
    if not os.path.exists(paths.VOICE):
        print("No voice chosen yet.")
        return
    with open(paths.VOICE, encoding="utf-8") as f:
        v = json.load(f)
    n = v["speakers"]["narrator"]
    print(f"In use: {v['mode']}, " + (os.path.basename(n["audio"]) if v["mode"] == "clone" else n["name"] if v["mode"] == "builtin" else v["model"]))
    others = [k for k in v["speakers"] if k != "narrator"]
    if others:
        print("Also: " + ", ".join(k.replace("narrator_", "mood ") for k in others))


def main():
    cmd, args = (sys.argv[1].lower(), sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    if cmd == "builtin":
        builtin(*args[:1])
    elif cmd == "clone":
        clone(*args[:1])
    elif cmd == "audition":
        audition()
    elif cmd == "train":
        train(*args[:1])
    elif cmd == "use" and args:
        use(args[0])
    elif cmd == "moods":
        import train_moods
        train_moods.main()
    elif cmd == "try":
        import speech
        need_gpu()
        s = speech.Speech()
        s.load()
        make_samples(s, " ".join(args) or None)
    else:
        status()


if __name__ == "__main__":
    main()
