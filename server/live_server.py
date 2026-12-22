"""The voice server. The mod starts it when the game starts and stops it with the game.

    .venv\\Scripts\\python.exe server\\live_server.py --parent-pid <game pid>

Protocol (TCP, 127.0.0.1:17600), one request per connection, one JSON line:
    {"op": "ping"}                  -> one JSON line: {"state": "loading|warming|ready|error", ...}
    {"op": "quit"}                  -> {"ok": true}, then the server exits
    {"op": "moods"}                 -> {"ok": true}; loads the mood picker if it isn't running yet
    {"op": "speak", "clip": NAME, "moods": true, "speaker": "Display name|BlueprintName"}
                                    -> frames: int32 little-endian length + payload
                                       length > 0: 16-bit mono PCM at 24 kHz
                                       length = 0: end of line
                                       length < 0: error, |length| bytes of UTF-8 text follow
NAME is a line name from data/lines.jsonl (key, key~variant, key@L, key@T; see build_lines.py). A new speak
request cancels the one in progress, as does closing the connection.

If the line's speaker is a character with a voice in data/voice.json, the quoted speech is read in that
voice and the rest by the narrator. @L/@T parts (stage direction around a line the game voices itself) and
lines without quotes stay with the narrator.
"""
from __future__ import annotations

import argparse
import ctypes
import gc
import json
import os
import queue
import socketserver
import struct
import subprocess
import sys
import threading
import time

import paths

paths.use_local_cache()

import numpy as np  # noqa: E402

import speech  # noqa: E402

LOG = None
STATE = {"state": "loading", "detail": "", "lines": 0, "served": 0, "since": time.time()}
VOICE: Voice = None
DIRECTOR: Director = None
TEXTS: dict = {}     # line name -> text to speak
SCENES: dict = {}    # line name -> dialogue folder, so the director knows when a new scene starts


def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    if LOG:
        try:
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def set_state(state, detail=""):
    STATE.update(state=state, detail=detail, since=time.time())
    log(f"state: {state} {detail}".rstrip())


def watch_parent(pid):
    """Exit when the game process ends, so the GPU memory is never left held."""
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE
    if not h:
        log(f"parent {pid} not found: exiting")
        os._exit(0)
    k32.WaitForSingleObject(h, 0xFFFFFFFF)
    log(f"parent {pid} ended: exiting")
    os._exit(0)


def load_lines():
    if not os.path.exists(paths.LINES):
        raise RuntimeError("the line list is missing: run setup.cmd again")
    with open(paths.LINES, encoding="utf-8") as f:
        for ln in f:
            r = json.loads(ln)
            TEXTS[r["name"]] = r["say"]
            SCENES[r["name"]] = r["scene"]
    STATE["lines"] = len(TEXTS)


class Job:
    def __init__(self, name, text):
        self.name = name
        self.text = text
        self.mood = None
        self.moods = True
        self.character = None     # who says the quoted speech, or None
        self.out = queue.Queue()
        self.cancel = threading.Event()


class Voice:
    """Owns the model; one worker thread runs every generation, one line at a time."""

    def __init__(self, a):
        self.a = a
        self.jobs = queue.Queue()
        self.current = None
        self.lock = threading.Lock()
        self.speech = None

    def load(self):
        self.speech = speech.Speech(log=log, decode=self.a.decode, max_steps=self.a.max_steps, chunk=self.a.chunk)
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError("no NVIDIA graphics card that PyTorch can use")
        free, _ = torch.cuda.mem_get_info()
        need = self.a.min_free_gb * 2**30
        t_end = time.time() + 60
        while free < need and time.time() < t_end:
            STATE["detail"] = f"waiting for graphics memory: {free / 2**30:.1f} GB free, need {self.a.min_free_gb} GB"
            time.sleep(2)
            free, _ = torch.cuda.mem_get_info()
        if free < need:
            raise RuntimeError(f"only {free / 2**30:.1f} GB of graphics memory free; need {self.a.min_free_gb} GB")
        self.speech.load()
        s = self.speech
        log(f"moods: {', '.join(s.moods) or 'none'}; characters: {', '.join(s.characters) or 'none'}")

    def warm(self):
        set_state("warming")
        for line in speech.TEST_LINES:
            t0 = time.time()
            for _ in self.speech.say(line):
                pass
            log(f"warm-up line in {time.time() - t0:.2f} s")
        for who in [f"narrator_{m}" for m in self.speech.moods] + self.speech.characters:
            for _ in self.speech.read("Yes. It will be done.", who):    # prepares this speaker's prompt
                pass

    def submit(self, job):
        with self.lock:
            if self.current is not None:
                self.current.cancel.set()      # the player moved on
            self.current = job
        self.jobs.put(job)

    def worker(self):
        while True:
            job = self.jobs.get()
            if job.cancel.is_set():
                job.out.put(None)
                continue
            t0 = time.time()
            self.speech.cancel = job.cancel
            if job.moods and DIRECTOR is not None:
                job.mood = DIRECTOR.decide(job.name, job.text)
                if job.cancel.is_set():
                    job.out.put(None)
                    continue
            first, audio_s, stages = None, 0.0, ""
            gen = None
            try:
                gen = self.speech.say(job.text, job.mood, job.character)
                for chunk, timing in gen:
                    if job.cancel.is_set():
                        break
                    pcm = np.clip(chunk, -1.0, 1.0)
                    if first is None:
                        first = time.time() - t0
                        if timing:      # where the wait went: reading the text, then the first chunk's frames
                            stages = f", prefill {timing.get('prefill_ms', 0):.0f} ms, first frames {timing.get('decode_ms', 0):.0f} ms"
                    audio_s += len(pcm) / speech.RATE
                    job.out.put((pcm * 32767.0).astype("<i2").tobytes())
                job.out.put(None)
            except Exception as e:   # noqa: BLE001
                log(f"{job.name}: generation failed: {e!r}")
                job.out.put(e)
            finally:
                if gen is not None:
                    try:
                        gen.close()
                    except Exception:   # noqa: BLE001
                        pass
            took = time.time() - t0
            STATE["served"] += 1
            log(f"{job.name}: {job.mood or 'calm'}{', ' + job.character if job.character else ''}, {len(job.text)} chars, "
                f"first audio {first if first is not None else -1:.2f} s, "
                f"{audio_s:.1f} s audio in {took:.1f} s (rtf {took / max(audio_s, 0.01):.2f}){stages}"
                + (", cancelled" if job.cancel.is_set() else ""))


class Director:
    """Chooses the narrator's tone live. A small classifier (mood_worker.py, its own process, on the CPU)
    judges each line on its own and gives probabilities for calm/tense/menace/rage/disgust/sad/warm. It is
    not shown the previous lines: with them it copied their tone onto neutral lines. The scene is handled
    here instead:
      - a mood starts only when the line itself is clearly that mood (>= ENTER and above calm). Menace and
        rage count together, because the classifier splits angry lines between them; the larger one is voiced;
      - only moods this voice has recordings for are considered; with just one of menace and rage, it reads
        all angry lines;
      - it carries on while the next lines still lean that way (>= STAY) for up to HOLD lines without fresh
        support, unless the classifier is sure (>= CALM_SURE) the line is calm;
      - never straight from one mood to another: the voice goes back to calm first;
      - a new scene (another dialogue folder, or 2 minutes of silence) starts calm.
    Cross-validated on 7,116 labelled lines: 4 % of lines get a mood the labels don't accept, and about half
    of the lines labelled with a mood are voiced with it. Nothing is decided ahead of time."""
    ENTER = 0.7
    STAY = 0.3
    HOLD = 2
    CALM_SURE = 0.7
    ANGER = ("menace", "rage")

    def __init__(self, moods):
        self.moods = moods
        self.proc = None
        self.ready = False
        self.answers = queue.Queue()
        self.n = 0
        self.scene = None
        self.last = 0.0
        self.tone = "calm"
        self.hold = 0

    def start(self):
        script = os.path.join(paths.ROOT, "server", "mood_worker.py")
        err = open(os.path.join(paths.LOGS, "mood_worker.log"), "a", encoding="utf-8")
        self.proc = subprocess.Popen([sys.executable, "-u", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=err, text=True, encoding="utf-8", cwd=paths.ROOT,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("ready"):
                self.ready = True
                log("moods: classifier ready")
            else:
                self.answers.put(msg)
        self.ready = False
        log("moods: classifier stopped; lines use the plain narrator")

    def ask(self, text, timeout):
        self.n += 1
        rid = self.n
        self.proc.stdin.write(json.dumps({"id": rid, "text": text}) + "\n")
        self.proc.stdin.flush()
        end = time.time() + timeout
        while time.time() < end:
            try:
                msg = self.answers.get(timeout=max(0.01, end - time.time()))
            except queue.Empty:
                break
            if msg.get("id") == rid:
                return msg
        return None

    def decide(self, name, text):
        """The mood to read this line in, or None for the plain narrator."""
        now = time.time()
        scene = SCENES.get(name)
        if scene != self.scene or now - self.last > 120:
            self.tone, self.hold = "calm", 0
        self.scene, self.last = scene, now
        verdict = "classifier not ready"
        if self.ready:
            try:
                res = self.ask(" ".join(text.split())[:600], timeout=3.0)
            except OSError as e:
                res = {"error": repr(e)}
            if not res:
                verdict = "no answer in time, tone kept"
            elif "error" in res:
                verdict = "classifier error " + res["error"][:120]
            else:
                verdict = self.judge(res["probs"], res.get("ms", -1))
        log(f"{name}: {verdict}")
        return None if self.tone == "calm" else self.tone

    def judge(self, probs, ms):
        calm = probs.get("calm", 0.0)
        angry = [t for t in self.ANGER if t in self.moods]
        anger = sum(probs.get(t, 0.0) for t in self.ANGER) if angry else 0.0      # menace + rage count together
        mood, pm = max(((t, probs.get(t, 0.0)) for t in self.moods if t not in self.ANGER), key=lambda x: x[1], default=(None, 0.0))
        if angry and anger > pm:
            mood, pm = max(angry, key=lambda t: probs.get(t, 0.0)), anger

        def support(t):
            return anger if t in self.ANGER else probs.get(t, 0.0)

        clear = pm >= self.ENTER and pm >= calm
        old = self.tone
        if self.tone == "calm":
            if clear:
                self.tone, self.hold = mood, 0
        elif clear and (mood == self.tone or (mood in self.ANGER and self.tone in self.ANGER)):
            self.hold = 0                                   # fresh support
        elif support(self.tone) >= self.STAY and self.hold < self.HOLD and calm < self.CALM_SURE:
            self.hold += 1
        else:
            self.tone, self.hold = "calm", 0                # never straight to another mood
        top = max(probs, key=probs.get)
        return f"reads as {top} {probs[top]:.2f} in {ms} ms, voice {old} -> {self.tone}"


class Handler(socketserver.StreamRequestHandler):
    disable_nagle_algorithm = True      # small frames go out at once

    def handle(self):
        try:
            req = json.loads(self.rfile.readline(65536).decode("utf-8") or "{}")
        except ValueError:
            return
        op = req.get("op")
        s = VOICE.speech if VOICE else None
        if op == "ping":
            self.reply({**STATE, "pid": os.getpid(), "moods": s.moods if s else [], "characters": s.characters if s else []})
        elif op == "quit":
            log("quit requested by the mod")
            self.reply({"ok": True})
            threading.Timer(0.2, lambda: os._exit(0)).start()
        elif op == "moods":
            start_director()
            self.reply({"ok": True})
        elif op == "speak":
            self.speak(req, s)

    def reply(self, obj):
        self.wfile.write((json.dumps(obj) + "\n").encode())
        self.wfile.flush()

    def speak(self, req, s):
        if STATE["state"] != "ready":
            return self.error(f"voice server is {STATE['state']}")
        name = req.get("clip") or ""
        text = TEXTS.get(name)
        if not text:
            return self.error(f"no text for {name}")
        job = Job(name, text)
        job.moods = bool(req.get("moods", True)) and bool(s.moods)
        if job.moods and DIRECTOR is None:
            start_director()
        if "@" not in name:      # @L/@T: the narration around a voiced line, never a character
            job.character = s.resolve_character(req.get("speaker"))
        VOICE.submit(job)
        try:
            while True:
                item = job.out.get()
                if item is None:
                    self.wfile.write(struct.pack("<i", 0))
                    break
                if isinstance(item, Exception):
                    self.error(str(item))
                    break
                self.wfile.write(struct.pack("<i", len(item)) + item)
                self.wfile.flush()
        except OSError:
            pass   # the mod closed the connection: stop generating
        finally:
            job.cancel.set()

    def error(self, msg):
        b = msg.encode("utf-8")[:4000]
        try:
            self.wfile.write(struct.pack("<i", -len(b)) + b)
        except OSError:
            pass


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = False


_DIRECTOR_LOCK = threading.Lock()


def start_director():
    """Load the mood picker (about 1 GB of memory, on the CPU) if this voice has moods and it isn't already
    there. Lines voiced before it is ready use the plain narrator."""
    global DIRECTOR
    with _DIRECTOR_LOCK:
        if DIRECTOR is not None or not VOICE or not VOICE.speech or not VOICE.speech.moods:
            return
        if not os.path.exists(os.path.join(paths.MOOD_MODEL, "config.json")):
            log("moods: the mood picker has not been made yet (voice.cmd moods); lines use the plain narrator")
            return
        d = Director(VOICE.speech.moods)
        try:
            d.start()
        except OSError as e:       # not tried again: DIRECTOR stays, never ready
            log(f"moods: could not start the classifier ({e}); lines use the plain narrator")
        DIRECTOR = d


def main():
    global LOG, VOICE
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=17600)
    ap.add_argument("--parent-pid", type=int, default=0)
    ap.add_argument("--chunk", type=int, default=8, help="80 ms frames per piece of audio sent to the game")
    ap.add_argument("--decode", choices=("fast", "library"), default="fast",
                    help="fast = fast_decode.py (same speech for the same random seed)")
    ap.add_argument("--max-steps", type=int, default=1024,
                    help="longest prompt + audio frames of one piece (1024 = over 70 s; pieces are under 250 characters)")
    ap.add_argument("--min-free-gb", type=float, default=3.5, help="graphics memory that must be free to start (the voice uses about 2.7)")
    ap.add_argument("--log", default=os.path.join(paths.LOGS, "voice_server.log"))
    ap.add_argument("--moods-off", action="store_true", help="moods are off in the mod: load the mood picker when first needed")
    a, unknown = ap.parse_known_args()      # a newer or older mod must not stop the voice from starting
    LOG = a.log
    os.makedirs(paths.LOGS, exist_ok=True)
    log(f"=== voice server, pid {os.getpid()}, parent {a.parent_pid}, port {a.port}")
    if unknown:
        log(f"ignored arguments: {unknown}")
    if a.parent_pid:
        threading.Thread(target=watch_parent, args=(a.parent_pid,), daemon=True).start()

    try:
        srv = Server(("127.0.0.1", a.port), Handler)
    except OSError as e:
        log(f"port {a.port} is taken ({e}); another voice server is probably running: exiting")
        sys.exit(3)
    VOICE = Voice(a)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        load_lines()
        VOICE.load()
        if not a.moods_off:
            start_director()
        VOICE.warm()
    except Exception as e:   # noqa: BLE001
        set_state("error", str(e) if isinstance(e, RuntimeError) else repr(e))
        while True:          # keep answering pings so the mod can show why
            time.sleep(3600)
    gc.collect()
    gc.freeze()       # the loaded model never becomes garbage: keep collections short while lines play
    threading.Thread(target=VOICE.worker, daemon=True).start()
    set_state("ready")
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
