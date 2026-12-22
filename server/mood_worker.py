"""The mood picker: a small classifier, started by live_server.py as its own process.

It reads one JSON request per line on stdin and answers one JSON line on stdout:

    -> {"id": 7, "text": "..."}
    <- {"id": 7, "probs": {"calm": 0.1, "menace": 0.83, ...}, "ms": 12}

The model (models/moods) is made on this PC by train_moods.py. It is small (82 M parameters) and runs on the
CPU, so it never takes graphics memory from the game. Prints {"ready": true} once loaded and exits when stdin
closes (the voice server ended). Smoothing over a scene is the Director's job in live_server.py.
"""
import json
import sys
import time

import paths

paths.use_local_cache()


def say(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main():
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    torch.set_num_threads(2)
    tok = AutoTokenizer.from_pretrained(paths.MOOD_MODEL)
    model = AutoModelForSequenceClassification.from_pretrained(paths.MOOD_MODEL).eval()
    tones = [model.config.id2label[i] for i in range(model.config.num_labels)]

    @torch.no_grad()
    def judge(text):
        enc = tok(text, truncation=True, max_length=192, return_tensors="pt")
        p = torch.softmax(model(**enc).logits.float(), -1)[0].tolist()
        return {t: round(v, 4) for t, v in zip(tones, p)}

    judge("The bridge falls quiet.")
    say({"ready": True})
    for raw in sys.stdin:
        try:
            req = json.loads(raw)
        except ValueError:
            continue
        t0 = time.time()
        try:
            say({"id": req.get("id"), "probs": judge(req.get("text") or ""), "ms": int((time.time() - t0) * 1000)})
        except Exception as e:   # noqa: BLE001
            say({"id": req.get("id"), "error": repr(e)[:300]})


if __name__ == "__main__":
    main()
