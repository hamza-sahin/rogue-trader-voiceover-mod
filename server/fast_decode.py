"""One captured CUDA graph per codec frame (drop-in for faster-qwen3-tts's frame loop).

faster_qwen3_tts.streaming.fast_generate_streaming replays two graphs per 80 ms frame with about 70
small GPU operations and three CPU-GPU synchronisations in between, and before every piece of text it
fills a 1,024-entry mask one element at a time. That is fine on an idle GPU; next to a running game each
small submission waits its turn. Here the whole frame (codebook predictor, embedding of the frame, talker
step, repetition penalty, sampling) is one graph, so a frame is one submission and one read-back (is it
the end of the line?).

The arithmetic, its order and the order of the random draws are the library's, so the same seed gives
the same codes: tools/check_decode.py checks that against the library's own loop.

    install(model, max_seq_len)     # model: faster_qwen3_tts.FasterQwen3TTS, before its first line

should_stop is asked before every frame, so a skipped line stops within one frame, not one chunk.
"""
import time

import torch

from faster_qwen3_tts import streaming
from faster_qwen3_tts.sampling import sample_logits

library_loop = streaming.fast_generate_streaming


class FrameGraph:
    """token + last hidden state -> 16 codes of this frame, next token, next hidden state."""

    def __init__(self, talker, predictor_graph, talker_graph, config, temperature, top_k, top_p, repetition_penalty):
        self.pg, self.tg = predictor_graph, talker_graph
        self.sampling = dict(temperature=temperature, top_k=top_k, top_p=top_p, do_sample=True)
        self.penalty = repetition_penalty
        self.model, self.head, self.embed = talker.model, talker.codec_head, talker.get_input_embeddings()
        dev, dt, hidden = talker_graph.device, talker_graph.dtype, config.hidden_size
        vocab, eos = config.vocab_size, config.codec_eos_token_id

        # Only audio codes and the end token may be drawn; the end token not in the first two frames.
        ids = torch.arange(vocab)
        special = ids >= max(0, vocab - 1024)
        self.no_special = (special & (ids != eos)).to(dev)
        self.no_special_no_end = (special | (ids == eos)).to(dev)
        # Embedding tables of codebooks 1..15 as one tensor: one lookup instead of fifteen.
        self.tables = torch.stack([e.weight for e in talker.code_predictor.get_input_embeddings()])
        self.books = torch.arange(self.tables.shape[0], device=dev)
        n = talker_graph.max_seq_len
        self.masks = torch.full((n, n), torch.finfo(dt).min, dtype=dt, device=dev).triu_(1)    # row p: slots 0..p visible

        # graph inputs and state
        self.token = torch.zeros(1, dtype=torch.long, device=dev)
        self.hidden = torch.zeros(1, 1, hidden, dtype=dt, device=dev)
        self.pad = torch.zeros(1, 1, hidden, dtype=dt, device=dev)
        self.position = torch.zeros(1, dtype=torch.long, device=dev)
        self.rope = torch.zeros(1, 1, dtype=torch.float32, device=dev)
        self.seen = torch.zeros(vocab, dtype=torch.bool, device=dev)
        self.blocked = self.no_special_no_end.clone()
        self.codes = torch.zeros(1 + self.tables.shape[0], dtype=torch.long, device=dev)
        self.graph = None

    def _frame(self):
        first = self.embed(self.token.unsqueeze(1))
        self.pg.static_cache.reset()
        self.pg.input_buf.copy_(torch.cat((self.hidden, first), dim=1))
        rest = self.pg._full_loop()
        self.codes.copy_(torch.cat([self.token, rest]))

        frame = torch.cat((first, self.tables[self.books, rest].unsqueeze(0)), dim=1).sum(1, keepdim=True) + self.pad
        pos = (self.rope + self.position.to(self.rope.dtype)).unsqueeze(0).expand(3, -1, -1)
        out = self.model(inputs_embeds=frame, attention_mask=self.masks[self.position].view(1, 1, 1, -1),
                         past_key_values=self.tg.static_cache, cache_position=self.position, position_ids=pos, use_cache=True)
        h = out.last_hidden_state

        logits = self.head(h[:, -1, :])
        self.seen.index_fill_(0, self.token, True)
        logits = torch.where(self.seen, torch.where(logits > 0, logits / self.penalty, logits * self.penalty), logits)
        self.token.copy_(sample_logits(logits.masked_fill(self.blocked, float("-inf")), **self.sampling))
        self.hidden.copy_(h[:, -1:, :])
        self.position.add_(1)

    @torch.inference_mode()
    def capture(self):
        self.pg._init_cache_layers()
        self.pg._build_attention_masks()
        self.tg._init_cache_layers()
        self.tg.static_cache.reset()
        self.graph = torch.cuda.CUDAGraph()
        side = torch.cuda.Stream()
        side.wait_stream(torch.cuda.current_stream())
        with torch.cuda.stream(side):
            for _ in range(3):          # warm-up on the capture stream, as the PyTorch notes ask
                self._frame()
            torch.cuda.synchronize()
            with torch.cuda.graph(self.graph):
                self._frame()
        torch.cuda.current_stream().wait_stream(side)
        torch.cuda.synchronize()


def install(model, max_seq_len, should_stop=lambda: False, log=print):
    """Give `model` a frame graph and a talker cache of max_seq_len slots (prompt + frames of one piece)."""
    from faster_qwen3_tts.talker_graph import TalkerGraph
    talker = model.model.model.talker
    config = model.model.model.config.talker_config
    model.talker_graph = TalkerGraph(talker.model, config, device=model.device, dtype=model.dtype, max_seq_len=max_seq_len)
    model.max_seq_len = max_seq_len
    fg = FrameGraph(talker, model.predictor_graph, model.talker_graph, config,
                    temperature=0.9, top_k=50, top_p=1.0, repetition_penalty=1.05)     # the library's defaults
    fg.capture()
    model._warmed_up = True             # the library's own two graphs are not needed

    @torch.inference_mode()
    def loop(talker, talker_input_embeds, attention_mask, trailing_text_hiddens, tts_pad_embed, config, predictor_graph,
             talker_graph, max_new_tokens=2048, min_new_tokens=2, temperature=0.9, top_k=50, top_p=1.0, do_sample=True,
             repetition_penalty=1.05, chunk_size=12):
        if not do_sample or talker_input_embeds.shape[0] != 1 \
                or (temperature, top_k, top_p, repetition_penalty) != (0.9, 50, 1.0, 1.05) or not bool(attention_mask.all()):
            raise RuntimeError("fast_decode: only one line at a time with the default sampling is supported")
        eos = config.codec_eos_token_id
        t0 = time.time()
        out = talker.forward(
            inputs_embeds=talker_input_embeds, attention_mask=attention_mask, use_cache=True, output_hidden_states=True,
            return_dict=True, trailing_text_hidden=trailing_text_hiddens, tts_pad_embed=tts_pad_embed,
            generation_step=None, past_hidden=None, past_key_values=None)
        fg.blocked.copy_(fg.no_special_no_end)
        fg.token.copy_(sample_logits(out.logits[:, -1, :].masked_fill(fg.blocked, float("-inf")), **fg.sampling))
        fg.hidden.copy_(out.past_hidden)
        fg.pad.copy_(tts_pad_embed)
        fg.seen.zero_()
        # A cloned voice is prompted with its recording, and the text left over after that is fed in one
        # token per frame; every other voice has the whole text in the prompt and only padding here.
        text, first = trailing_text_hiddens, out.generation_step
        feed = text.shape[1] - first if text.shape[1] > 1 else 0
        start = talker_graph.prefill_kv(out.past_key_values)
        fg.position.fill_(start)
        deltas = getattr(talker, "rope_deltas", None)
        fg.rope.zero_() if deltas is None else fg.rope.copy_(deltas.reshape(1, 1))

        frames, done, chunk = [], 0, 0
        t_prefill, t_chunk = time.time() - t0, time.time()
        for step in range(min(max_new_tokens, max_seq_len - 1 - start)):
            if step == min_new_tokens - 1:
                fg.blocked.copy_(fg.no_special)         # from here on the line may end
            if step and fg.token.item() == eos:
                break
            if should_stop():
                return
            if step < feed:
                fg.pad.copy_(text[:, first + step].unsqueeze(1))
            elif step == feed:
                fg.pad.copy_(tts_pad_embed)
            fg.graph.replay()
            frames.append(fg.codes.clone())
            if len(frames) == chunk_size:
                done += chunk_size
                yield torch.stack(frames), {"chunk_index": chunk, "chunk_steps": chunk_size, "is_final": False,
                                            "prefill_ms": t_prefill * 1000 if chunk == 0 else 0,
                                            "decode_ms": (time.time() - t_chunk) * 1000, "total_steps_so_far": done}
                frames, chunk, t_chunk = [], chunk + 1, time.time()
        else:
            log(f"a piece reached the limit of {max_seq_len} steps and was cut off")
        if frames:
            yield torch.stack(frames), {"chunk_index": chunk, "chunk_steps": len(frames), "is_final": True,
                                        "prefill_ms": t_prefill * 1000 if chunk == 0 else 0,
                                        "decode_ms": (time.time() - t_chunk) * 1000, "total_steps_so_far": done + len(frames)}

    streaming.fast_generate_streaming = loop
    return fg
