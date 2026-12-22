"""Train the speech model on your recordings (voice.cmd train).

Every speaker in voices/ becomes a speaker of the model: "narrator" in codec row 3000, moods in 3001-3006,
characters from 3010. A speaker's row holds the average voice fingerprint of their clips (the Base model's own
speaker encoder); training then teaches the model how that person actually speaks.

Based on finetuning/sft_12hz.py from github.com/QwenLM/Qwen3-TTS (Apache-2.0), changed to fit a 12 GB card and
to train what the model does when it speaks:
  - fp32 weights with bf16 autocast, Adafactor without momentum, gradient checkpointing, text vocabulary frozen;
  - text goes through text_projection, as at inference (the 0.6B model needs it);
  - labels are shifted once, not twice;
  - the code predictor gets the hidden state of the previous frame, as at inference;
  - length-bucketed batches, a time budget, and it stops and saves if the game starts.
"""
import json
import math
import os
import random
import shutil
import time

import paths

ROWS = {"narrator": 3000, **{"narrator_" + m: 3001 + i for i, m in enumerate(paths.MOODS)}}
CHARACTER_ROW = 3010
MAX_CHARACTERS = 60
MOOD_STRENGTH = 1.5      # the encoder mostly ignores emotion, so a mood's difference from the narrator is widened


def rows_for(names):
    ids = {n: ROWS[n] for n in names if n in ROWS}
    others = sorted(n for n in names if n not in ROWS)[:MAX_CHARACTERS]
    ids.update({n: CHARACTER_ROW + i for i, n in enumerate(others)})
    return ids


def encode(found, log):
    """Voice fingerprints and audio codes. -> (training rows, {speaker: vector})"""
    paths.quiet_libraries()
    import librosa
    import torch
    from qwen_tts import Qwen3TTSTokenizer
    from qwen_tts.inference.qwen3_tts_model import Qwen3TTSModel
    from transformers import AutoConfig
    from qwen_dataset import TTSDataset
    cos = torch.nn.functional.cosine_similarity
    tts = Qwen3TTSModel.from_pretrained(paths.BASE_MODEL, device_map="cuda:0", dtype=torch.float32, attn_implementation="sdpa")
    ds = TTSDataset([], tts.processor, AutoConfig.from_pretrained(paths.BASE_MODEL))

    def fingerprint(path):
        y, _ = librosa.load(os.path.join(paths.ROOT, path), sr=24000, mono=True)
        with torch.no_grad():
            return tts.model.speaker_encoder(ds.extract_mels(audio=y, sr=24000).to("cuda:0"))[0].float().cpu()

    vectors, keep = {}, []
    for name, rows in found.items():
        v = torch.stack([fingerprint(r["audio"]) for r in rows])
        center = torch.nn.functional.normalize(v, dim=1).mean(0)
        sims = cos(v, center.unsqueeze(0), dim=1)
        ok = sims >= max(0.5, sims.median().item() - 0.15)     # another person's voice among the recordings
        if name.startswith("narrator_"):
            ok[:] = True
        vec = v[ok].mean(0)
        vectors[name] = vec * (v[ok].norm(dim=1).mean() / vec.norm())
        if not name.startswith("narrator_"):                  # moods are only fingerprints: too few clips to learn from
            keep += [dict(r, speaker=name) for r, k in zip(rows, ok.tolist()) if k]
        if not ok.all():
            log(f"  {name}: left out {int((~ok).sum())} clips that sound like someone else")
    base = vectors["narrator"]
    for name in [n for n in vectors if n.startswith("narrator_")]:
        v = base + MOOD_STRENGTH * (vectors[name] - base)
        vectors[name] = v * (base.norm() / v.norm())
    del tts
    torch.cuda.empty_cache()

    tok = Qwen3TTSTokenizer.from_pretrained(os.path.join(paths.BASE_MODEL, "speech_tokenizer"), device_map="cuda:0")
    keep.sort(key=lambda r: r["seconds"])           # similar lengths per batch: less padding
    out = []
    for i in range(0, len(keep), 16):
        batch = keep[i:i + 16]
        codes = tok.encode([os.path.join(paths.ROOT, r["audio"]) for r in batch]).audio_codes
        for r, c in zip(batch, codes):
            out.append({"audio": r["audio"], "text": r["text"], "ref_audio": r["audio"], "speaker": r["speaker"],
                        "seconds": r["seconds"], "audio_codes": c.cpu().tolist()})
    del tok
    torch.cuda.empty_cache()
    return out, vectors


def save(model, vectors, name, log):
    """A finished voice in models/<name>: the official custom-voice layout, with every speaker in its row."""
    import torch
    from safetensors.torch import save_file
    folder = os.path.join(paths.MODELS, name)
    if os.path.exists(folder):
        shutil.rmtree(folder)
    os.makedirs(folder)
    for f in os.listdir(paths.BASE_MODEL):
        src = os.path.join(paths.BASE_MODEL, f)
        if f == "speech_tokenizer":
            shutil.copytree(src, os.path.join(folder, f))
        elif os.path.isfile(src) and f not in ("model.safetensors", "README.md", ".gitattributes", ".complete"):
            shutil.copy(src, folder)
    ids = rows_for(vectors)
    with open(os.path.join(paths.BASE_MODEL, "config.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["tts_model_type"] = "custom_voice"
    cfg["talker_config"]["spk_id"] = ids
    cfg["talker_config"]["spk_is_dialect"] = {n: False for n in ids}
    with open(os.path.join(folder, "config.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    sd = {k: v.detach().to("cpu", torch.bfloat16).contiguous() for k, v in model.state_dict().items()
          if not k.startswith("speaker_encoder")}
    for n, row in ids.items():
        sd["talker.model.codec_embedding.weight"][row] = vectors[n].to(torch.bfloat16)
    save_file(sd, os.path.join(folder, "model.safetensors"))
    with open(os.path.join(folder, "speakers.json"), "w", encoding="utf-8") as f:
        json.dump(sorted(ids), f)
    log(f"  saved models/{name}")
    return name


def run(found, minutes=None, name=None, batch=2, accum=8, lr=1e-5, log=lambda m: print(m, flush=True)):
    """found: {speaker: clips} from voice.gather(). -> names of the saved voices, the last one the finished one."""
    paths.fetch(paths.BASE_MODEL)
    hours = sum(r["seconds"] for n, rows in found.items() if not n.startswith("narrator_") for r in rows) / 3600
    if minutes is None:       # about two passes over the recordings on an RTX 4070 SUPER, 10-75 minutes
        minutes = max(10.0, min(75.0, hours * 4))
    if hours < 0.5:
        log(f"Only {hours * 60:.0f} minutes of speech: cloning (voice clone) will probably sound better than training.")
    log(f"Training on {hours * 60:.0f} minutes of speech for {minutes:.0f} minutes. The voice before that point is kept too.")
    log("Preparing the recordings ...")
    data, vectors = encode(found, log)

    import torch
    from qwen_tts.inference.qwen3_tts_model import Qwen3TTSModel
    from transformers import AutoConfig
    from transformers.optimization import Adafactor
    from qwen_dataset import TTSDataset
    torch.manual_seed(1)
    tts = Qwen3TTSModel.from_pretrained(paths.BASE_MODEL, device_map="cuda:0", dtype=torch.float32, attn_implementation="sdpa")
    model = tts.model
    dev = model.device
    ds = TTSDataset(data, tts.processor, AutoConfig.from_pretrained(paths.BASE_MODEL))
    # The speaker's fingerprint is put in directly below, so the per-row reference mel is never used.
    mel = torch.zeros(1, 1, 1)
    ds.extract_mels = lambda audio, sr: mel
    ds._normalize_audio_inputs = lambda x: [(None, 24000)]

    model.speaker_encoder.requires_grad_(False)
    model.talker.model.text_embedding.weight.requires_grad_(False)
    model.talker.model.text_embedding.to(torch.bfloat16)
    for mod in (model.talker.model, model.talker.code_predictor.model):
        mod.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    codec = getattr(getattr(model, "speech_tokenizer", None), "model", None)
    if isinstance(codec, torch.nn.Module):
        codec.to("cpu")                      # 600 MB that training never touches
    torch.cuda.empty_cache()
    params = [p for p in model.parameters() if p.requires_grad]
    opt = Adafactor(params, lr=lr, relative_step=False, scale_parameter=False, warmup_init=False,
                    beta1=None, weight_decay=0.01, clip_threshold=1.0)
    on_gpu = {k: v.to(dev) for k, v in vectors.items()}
    predictor, embed = model.talker.code_predictor, model.talker.get_input_embeddings()

    def loss_of(idx):
        b = ds.collate_fn([ds[i] for i in idx])
        ids, codes = b["input_ids"].to(dev), b["codec_ids"].to(dev)
        mask, attn, labels = b["codec_mask"].to(dev), b["attention_mask"].to(dev), b["codec_0_labels"].to(dev)
        books = predictor.get_input_embeddings()
        with torch.autocast("cuda", dtype=torch.bfloat16):
            text = model.talker.text_projection(model.talker.model.text_embedding(ids[:, :, 0]))
            emb = text * b["text_embedding_mask"].to(dev) + model.talker.model.codec_embedding(ids[:, :, 1]) * b["codec_embedding_mask"].to(dev)
            emb[:, 6, :] = torch.stack([on_gpu[data[i]["speaker"]] for i in idx]).to(emb.dtype)
            for i in range(1, 16):
                emb = emb + books[i - 1](codes[:, :, i]) * mask.unsqueeze(-1)
            out = model.talker(inputs_embeds=emb[:, :-1, :], attention_mask=attn[:, :-1], output_hidden_states=True)
            first = torch.nn.functional.cross_entropy(out.logits.float().reshape(-1, out.logits.shape[-1]),
                                                      labels[:, 1:].reshape(-1), ignore_index=-100)
            before = out.hidden_states[0][-1][mask[:, 1:]]        # the state that chose this frame's first code
            c = codes[mask]
            seq = [before.unsqueeze(1), embed(c[:, :1])] + [books[i - 1](c[:, i:i + 1]) for i in range(1, 15)]
            logits = predictor.forward_finetune(inputs_embeds=torch.cat(seq, dim=1)).logits
            rest = torch.nn.functional.cross_entropy(logits.float().reshape(-1, logits.shape[-1]), c[:, 1:].reshape(-1))
        return first + 0.3 * rest

    name = name or time.strftime("my-voice-%m%d-%H%M")
    saved, half = [], minutes * 2 / 3
    model.train()
    torch.cuda.reset_peak_memory_stats()
    t0 = guard = time.time()
    step = micro = epoch = 0
    recent, shown = [], t0
    done = False
    while not done:
        order = sorted(range(len(data)), key=lambda i: len(data[i]["audio_codes"]))
        batches = [order[i:i + batch] for i in range(0, len(order), batch)]
        random.Random(epoch).shuffle(batches)
        for idx in batches:
            loss = loss_of(idx)
            (loss / accum).backward()
            recent.append(loss.item())
            micro += 1
            if micro % accum == 0:
                spent = (time.time() - t0) / 60
                now = lr * min(1.0, (step + 1) / 30) * (0.1 + 0.9 * 0.5 * (1 + math.cos(math.pi * min(1.0, spent / minutes))))
                for g in opt.param_groups:
                    g["lr"] = now
                torch.nn.utils.clip_grad_norm_(params, 1.0)
                opt.step()
                opt.zero_grad(set_to_none=True)
                step += 1
                spent = (time.time() - t0) / 60
                if time.time() - shown > 60 or step == 1:
                    log(f"  {spent:4.0f} of {minutes:.0f} min, pass {epoch + 1}, step {step}, loss {sum(recent) / len(recent):.3f}, "
                        f"{torch.cuda.max_memory_allocated() / 2**30:.1f} GB")
                    recent, shown = [], time.time()
                if not saved and spent >= half:
                    saved.append(save(model, vectors, f"{name}-early", log))
                if spent >= minutes:
                    done = True
                    break
            if time.time() - guard > 15:
                guard = time.time()
                if paths.game_running():
                    log("Rogue Trader was started: saving what is trained so far and stopping.")
                    done = True
                    break
        epoch += 1
    saved.append(save(model, vectors, name, log))
    log(f"Trained {step} steps ({epoch} passes) in {(time.time() - t0) / 60:.0f} minutes.")
    with torch.no_grad():
        del opt, params, model, tts, predictor, embed, on_gpu
    return saved
