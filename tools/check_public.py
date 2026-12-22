"""Refuses to let voices, game text or personal details into the repository. Run before every push.

    python tools/check_public.py [--game "D:\\...\\Warhammer 40,000 Rogue Trader"] [--private words.txt] [--zip FILE]

Checks every file Git tracks (or everything in the zip): only known text file types, nothing large, no string of
40 or more characters that is also in the game's English texts, and none of the words in the private list (one
per line, kept outside the repository: names, paths, addresses).
"""
import argparse
import json
import os
import re
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEXT = {".py", ".cs", ".csproj", ".md", ".txt", ".tsv", ".json", ".ps1", ".cmd", ""}
SPAN = 40


def flat(s):
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--game")
    ap.add_argument("--private")
    ap.add_argument("--zip")
    a = ap.parse_args()
    if a.zip:
        z = zipfile.ZipFile(a.zip)
        found = {n.replace("\\", "/"): z.read(n) for n in z.namelist() if not n.endswith(("/", "\\"))}
    else:
        names = subprocess.run(["git", "-C", ROOT, "ls-files", "-z"], capture_output=True, check=True).stdout.decode().split("\0")
        found = {n: open(os.path.join(ROOT, n), "rb").read() for n in names if n}
    bad = []
    words = []
    if a.private:
        with open(a.private, encoding="utf-8") as f:
            words = [w.strip().lower() for w in f if w.strip()]
    game = set()
    if a.game:
        with open(os.path.join(a.game, "WH40KRT_Data", "StreamingAssets", "Localization", "enGB.json"), encoding="utf-8-sig") as f:
            for v in json.load(f)["strings"].values():
                t = flat(re.sub(r"\{[^}]*\}|<[^>]*>", " ", v["Text"] if isinstance(v, dict) else v))
                game.update(t[i:i + SPAN] for i in range(0, len(t) - SPAN + 1))
    for name, raw in found.items():
        ext = os.path.splitext(name)[1].lower() if not os.path.basename(name).startswith(".") else ""
        dll = a.zip and name.endswith("mod/RTNarrator.dll")
        if ext not in TEXT and not dll:
            bad.append(f"{name}: file type {ext} does not belong here")
        if len(raw) > 600_000:
            bad.append(f"{name}: {len(raw)} bytes")
        low = raw.lower()
        for w in words:
            if w.encode() in low or w.encode("utf-16-le") in low:
                bad.append(f"{name}: contains private word {w!r}")
        if game:
            t = flat(raw.decode("utf-8", "ignore"))
            hit = next((t[i:i + SPAN] for i in range(len(t) - SPAN + 1) if t[i:i + SPAN] in game), None)
            if hit:
                bad.append(f"{name}: game text {hit!r}")
    print("\n".join(bad) if bad else f"clean: {len(found)} files" + ("" if game else " (game text not checked: no --game)"))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
