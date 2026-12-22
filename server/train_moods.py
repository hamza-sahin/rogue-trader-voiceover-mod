"""Make the mood picker on this PC (voice.cmd moods). Takes a minute or two.

mood_labels.tsv says how 7,116 of the game's lines are meant (calm, tense, menace, rage, disgust, sad, warm, and
other moods that would also fit). It holds line names only; the text comes from data/lines.jsonl, which setup
built from your game. This teaches those labels to j-hartmann/emotion-english-distilroberta-base (downloaded
from Hugging Face), whose own seven emotions are the starting point, and saves the result in models/moods.
"""
import json
import math
import os
import random
import time

import paths

TONES = ["calm", "tense", "menace", "rage", "disgust", "sad", "warm"]
FROM = {"calm": "neutral", "tense": "fear", "menace": "anger", "rage": "anger", "disgust": "disgust", "sad": "sadness", "warm": "joy"}
LABELS = os.path.join(paths.ROOT, "server", "mood_labels.tsv")


def load():
    """[(text, target)] with 0.75 on the main mood and 0.25 shared by the others that fit."""
    import numpy as np
    with open(paths.LINES, encoding="utf-8") as f:
        text = {r["name"]: r["say"] for r in map(json.loads, f)}
    out = []
    with open(LABELS, encoding="utf-8") as f:
        for ln in f:
            if ln.startswith("#") or not ln.strip():
                continue
            name, main, *also = ln.rstrip("\n").split("\t")
            also = [a for a in (also[0].split(",") if also else []) if a]
            if name not in text:          # the game's text changed since
                continue
            t = np.zeros(len(TONES), dtype=np.float32)
            t[TONES.index(main)] = 0.75 if also else 1.0
            for a in also:
                t[TONES.index(a)] += 0.25 / len(also)
            out.append((text[name], t))
    return out


def new_model():
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    tok = AutoTokenizer.from_pretrained(paths.EMOTION_MODEL)
    m = AutoModelForSequenceClassification.from_pretrained(paths.EMOTION_MODEL)
    old = {v: int(k) for k, v in m.config.id2label.items()}
    head = m.classifier.out_proj
    new = torch.nn.Linear(head.weight.shape[1], len(TONES))
    with torch.no_grad():
        for i, t in enumerate(TONES):
            new.weight[i], new.bias[i] = head.weight[old[FROM[t]]], head.bias[old[FROM[t]]]
        new.bias[TONES.index("rage")] -= 1.0          # anger usually reads as menace in this game
    m.classifier.out_proj = new
    m.num_labels = m.config.num_labels = len(TONES)
    m.config.id2label = dict(enumerate(TONES))
    m.config.label2id = {t: i for i, t in enumerate(TONES)}
    m.config.problem_type = "multi_label_classification"
    return tok, m


def train(data, device, epochs=4, lr=3e-5, bs=16, seed=1):
    import numpy as np
    import torch
    torch.manual_seed(seed)
    random.seed(seed)
    tok, m = new_model()
    m = m.to(device).train()
    opt = torch.optim.AdamW(m.parameters(), lr=lr, weight_decay=0.01)
    steps = epochs * math.ceil(len(data) / bs)
    warm = int(0.1 * steps)
    sched = torch.optim.lr_scheduler.LambdaLR(opt, lambda s: (s + 1) / warm if s < warm else max(0.0, (steps - s) / (steps - warm)))
    for ep in range(epochs):
        order = list(range(len(data)))
        random.shuffle(order)
        for i in range(0, len(order), bs):
            part = [data[j] for j in order[i:i + bs]]
            enc = tok([t for t, _ in part], truncation=True, max_length=192, padding=True, return_tensors="pt").to(device)
            y = torch.tensor(np.stack([t for _, t in part])).to(device)
            loss = -(y * torch.log_softmax(m(**enc).logits, -1)).sum(-1).mean()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(m.parameters(), 1.0)
            opt.step()
            sched.step()
            opt.zero_grad()
        print(f"  pass {ep + 1} of {epochs}", flush=True)
    return tok, m.eval()


def main():
    paths.fetch(paths.EMOTION_MODEL)
    import torch
    t0 = time.time()
    data = load()
    print(f"Making the mood picker from {len(data)} labelled lines ...", flush=True)
    tok, m = train(data, "cuda" if torch.cuda.is_available() else "cpu")
    m.save_pretrained(paths.MOOD_MODEL)
    tok.save_pretrained(paths.MOOD_MODEL)
    del m
    torch.cuda.empty_cache()
    print(f"Mood picker ready ({time.time() - t0:.0f} s)")


if __name__ == "__main__":
    paths.use_local_cache()
    main()
