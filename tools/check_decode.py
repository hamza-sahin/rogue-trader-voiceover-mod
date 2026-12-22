"""Does fast_decode.py speak exactly like the library's own loop? Run after updating faster-qwen3-tts or PyTorch.

    .venv\\Scripts\\python.exe tools\\check_decode.py          (uses the voice in use; close the game first)

Every line is generated twice with the same random seed, once by each loop, and the audio codes are compared.
Differences in a few lines can also come from rounding on the graphics card; differences in all of them mean
the library changed and fast_decode.py must follow (the server falls back to the library with --decode library).
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
import paths  # noqa: E402

paths.use_local_cache()
import torch  # noqa: E402
import speech  # noqa: E402

LINES = speech.TEST_LINES + ["Yes.", "No one answers. The door stays shut, and after a while the footsteps move away."]


def run(decode):
    from faster_qwen3_tts import streaming
    s = speech.Speech(decode=decode)
    s.load()
    base, codes = streaming.fast_generate_streaming, []

    def recorder(*a, **k):
        for c, timing in base(*a, **k):
            codes.append(c.cpu())
            yield c, timing
    streaming.fast_generate_streaming = recorder
    out, first, spent, audio = [], [], 0.0, 0.0
    try:
        s.whole(LINES[0])
        for seed in (1, 2):
            for line in LINES:
                codes.clear()
                torch.manual_seed(seed)
                torch.cuda.manual_seed_all(seed)
                t0, f = time.time(), None
                for a, _ in s.read(line, "narrator"):
                    f = f or time.time() - t0
                    audio += len(a) / speech.RATE
                spent += time.time() - t0
                first.append(f)
                out.append(torch.cat(codes))
    finally:
        streaming.fast_generate_streaming = base
    print(f"{decode:8s} first audio {sorted(first)[len(first) // 2]:.2f} s, {spent / audio:.2f} s of work per second of speech")
    return out


if __name__ == "__main__":
    lib = run("library")
    torch.cuda.empty_cache()
    fast = run("fast")
    same = [a.shape == b.shape and bool((a == b).all()) for a, b in zip(lib, fast)]
    print(f"identical: {sum(same)} of {len(same)}")
    sys.exit(0 if all(same) else 1)
