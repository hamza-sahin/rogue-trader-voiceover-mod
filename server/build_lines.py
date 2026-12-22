"""Build the list of lines the narrator reads, from your own copy of the game. Run by setup.

    python build_lines.py <game folder>

The game ships its dialogue structure in Modding/WhRtModificationTemplate.tar (Owlcat's official modding kit)
and its English text in WH40KRT_Data/StreamingAssets/Localization. This reads both, changes neither, and writes:
    data/lines.jsonl      one row per line: name, say (the text to speak), scene (its dialogue)
    data/variants.json    the forms of lines whose text depends on the game's state, for the mod
    data/live_lines.txt   every line name, for the mod

What gets read:
  * dialogue cues, book events and space events the game does not voice: the whole line, narration and speech;
  * lines the game voices itself: only the stage direction before / after the actor (name@L / name@T);
  * never: your own answers, barks, test content, drafts, interface text.
"""
import collections
import json
import os
import re
import sys
import tarfile

import clipkey
import paths
import rt_text

TEMPLATE = os.path.join("Modding", "WhRtModificationTemplate.tar")
LOCALIZATION = os.path.join("WH40KRT_Data", "StreamingAssets", "Localization")
CUE = re.compile(rb'"\$type": "[0-9a-f]+, BlueprintCue"')


def loc_key(obj):
    """Key the game sees after LocalizedString.Dereference: own key, else the shared string's."""
    if isinstance(obj, dict):
        shared = obj.get("Shared")
        if not obj.get("m_Key") and isinstance(shared, dict) and shared.get("stringkey"):
            return shared["stringkey"]
        return obj.get("m_Key") or obj.get("stringkey") or None
    return None


def is_test(path):
    p = "/" + path
    return "/Test/" in p or "/QA/" in p or "Test_Areas" in p or "/TestArea" in p


def cues(game):
    """(text key, blueprint path) of every dialogue cue in the modding kit."""
    with tarfile.open(os.path.join(game, TEMPLATE)) as tf:
        for m in tf:
            if not m.isfile() or not m.name.endswith(".jbp") or "/Blueprints/" not in m.name:
                continue
            raw = tf.extractfile(m).read()
            if not CUE.search(raw[:400]):
                continue
            j = json.loads(raw.decode("utf-8-sig"))
            key = loc_key(j["Data"].get("Text"))
            path = m.name.split("/Blueprints/", 1)[1]
            if key and not j.get("Meta", {}).get("ShadowDeleted") and not is_test(path):
                yield key, path


def strings(game, name):
    with open(os.path.join(game, LOCALIZATION, name), encoding="utf-8-sig") as f:
        return {k: v.get("Text") or "" for k, v in json.load(f)["strings"].items()}


def build(game):
    text, sound = strings(game, "enGB.json"), strings(game, "Sound.json")
    rows, variants, stats = {}, {}, collections.Counter()

    def add(name, say, path):
        rows.setdefault(name, {"name": name, "say": rt_text.speakable(say), "scene": os.path.dirname(path)})

    for key, path in sorted(cues(game), key=lambda c: (c[1], c[0])):
        raw = text.get(key, "")
        if not raw.strip():
            stats["empty"] += 1
            continue
        if sound.get(key):
            stats["voiced by the game"] += 1
            for part, t in zip("LT", rt_text.interstitial(raw)):
                if t:
                    add(clipkey.clip_name(key, part=part), t, path)
            continue
        try:
            forms = [(vid, t) for vid, t in rt_text.variants(raw) if rt_text.has_words(t)]
        except rt_text.Unsupported:
            stats["not dialogue"] += 1
            continue
        if len(forms) > 1 or (forms and forms[0][0]):
            variants[key] = [{"id": vid, "text": t} for vid, t in forms]
        for vid, t in forms:
            add(clipkey.clip_name(key, vid), t, path)
    return rows, variants, stats


def write(path, data):
    with open(path + ".tmp", "w", encoding="utf-8", newline="\n") as f:
        f.write(data)
    os.replace(path + ".tmp", path)


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    game = sys.argv[1]
    for need in (TEMPLATE, os.path.join(LOCALIZATION, "enGB.json"), os.path.join(LOCALIZATION, "Sound.json")):
        if not os.path.exists(os.path.join(game, need)):
            sys.exit(f"Not found: {os.path.join(game, need)}\nIf the game is installed there, let Steam verify its files, then try again.")
    rows, variants, stats = build(game)
    if len(rows) < 1000:
        sys.exit(f"Only {len(rows)} lines found: this version of the game stores its dialogue differently.")
    os.makedirs(paths.DATA, exist_ok=True)
    write(paths.LINES, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows.values()))
    write(os.path.join(paths.DATA, "variants.json"), json.dumps({"variants": variants}, ensure_ascii=False))
    write(os.path.join(paths.DATA, "live_lines.txt"), "\n".join(sorted(rows)) + "\n")
    print(f"{len(rows)} lines to read, {len(variants)} with more than one form ({dict(stats)})")


if __name__ == "__main__":
    main()
