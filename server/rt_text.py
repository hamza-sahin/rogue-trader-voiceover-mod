"""Turn Rogue Trader string markup into text for the narrator.

Template rules, as the game (1.7.1) applies them:
  {mf|male|female[|..]}   gender of the acting unit (main character by default)  -> variant
  {rt_mf|male|female}     main character's original gender                       -> variant
  {nc|a|b}                a if the current cue's tag conditions pass, else b      -> variant
  {name} / {rt_name}      character name                                          -> stand-in
  {petname}               the pet's chosen name                                   -> stand-in
  {n}..{/n}               narrator span (italic in game); read in audiobook mode
  {g|..}x{/g} {d|..}x{/d} {m|..}x{/m}   tooltip links: keep x
  {br}                    line break
Lines with other tokens ({uip|..}, {console_bind|..}, ...) are UI strings: skipped.

Variable lines produce one text per variant; the plugin chooses the variant by comparing word
lists with the text the game actually rendered, so stand-ins only need to be close enough.
"""
from __future__ import annotations

import itertools
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))

# The Rogue Trader is "Lord Captain" in-game for either gender (3,036 uses, "Lady Captain" once).
NAME_STANDIN = "Lord Captain"
PET_STANDIN = "your pet"

SKIP_MARKERS = re.compile(r"\[(draft|obsolete|missing data|test|input)\]", re.I)
KNOWN = {"mf", "rt_mf", "nc", "name", "rt_name", "petname", "n", "/n", "g", "/g", "d", "/d", "m", "/m", "br"}
ANGLE = re.compile(r"<[^>]*>")
SPACES = re.compile(r"[ \t ]+")
SENT_START = re.compile(r'(^|[.!?]["”’\']?\s+|^["“]|\n\s*["“]?)$')


class Unsupported(Exception):
    pass


def _parse_token(s: str, i: int):
    """s[i] == '{'. Returns (end_index, name, [raw params])."""
    j = i + 1
    while j < len(s) and s[j] not in "|}":
        j += 1
    if j >= len(s):
        raise Unsupported("unterminated token")
    name = s[i + 1:j]
    params = []
    if s[j] == "}":
        return j + 1, name, params
    j += 1
    depth, start = 0, j
    while j < len(s):
        c = s[j]
        if c == "{":
            depth += 1
        elif c == "}":
            if depth == 0:
                params.append(s[start:j])
                return j + 1, name, params
            depth -= 1
        elif c == "|" and depth == 0:
            params.append(s[start:j])
            start = j + 1
        j += 1
    raise Unsupported("unterminated token")


def tokens(s: str):
    """All token names in s, nested ones included (lowercased)."""
    out = []
    i = 0
    while i < len(s):
        if s[i] == "{":
            j, name, params = _parse_token(s, i)
            out.append(name.lower())
            for p in params:
                out += tokens(p)
            i = j
        else:
            i += 1
    return out


def _render(s: str, gender: int, cond: int) -> str:
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        if c != "{":
            out.append(c)
            i += 1
            continue
        j, name, params = _parse_token(s, i)
        low = name.lower()
        prev = "".join(out)
        if low in ("mf", "rt_mf"):
            pick = params[gender] if len(params) > gender else ""
            out.append(_render(pick, gender, cond))
        elif low == "nc":
            pick = params[cond] if len(params) > cond else ""
            out.append(_render(pick, gender, cond))
        elif low in ("name", "rt_name"):
            # "Rogue Trader {name} von Valancius" -> "Rogue Trader von Valancius"
            if prev.rstrip().endswith("Rogue Trader") and s[j:].startswith(" von "):
                out = [prev.rstrip()]
            else:
                out.append(NAME_STANDIN)
        elif low == "petname":
            out.append(PET_STANDIN[0].upper() + PET_STANDIN[1:] if SENT_START.search(prev) else PET_STANDIN)
        elif low == "br":
            out.append("\n")
        elif low in KNOWN:
            pass  # {n} {/n} {g|..} {/g} ...: markup only
        else:
            raise Unsupported(name)
        i = j
    return "".join(out)


def tidy(t: str) -> str:
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = ANGLE.sub("", t)
    t = t.replace("…", "...").replace("\r", "")
    lines = [SPACES.sub(" ", ln).strip() for ln in t.split("\n")]
    lines = [ln for ln in lines if ln]
    # Separate lines (headings, lists) are separate sentences when read aloud:
    # close a line that has no ending punctuation.
    out = []
    for i, ln in enumerate(lines):
        if i < len(lines) - 1 and not re.search(r"[.!?:;,\"'”’—\-)]$", ln):
            ln += "."
        out.append(ln)
    t = " ".join(out)
    t = re.sub(r"\s+([,.!?;:])", r"\1", t)
    t = re.sub(r'"\s*"', '" "', t)
    return t.strip()


def _lexicon():
    path = os.path.join(HERE, "lexicon.tsv")
    rules = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for ln in f:
                ln = ln.rstrip("\n")
                if not ln or ln.startswith("#") or "\t" not in ln:
                    continue
                word, say = ln.split("\t", 1)
                rules.append((re.compile(r"\b" + re.escape(word) + r"\b"), say))
    return rules


LEXICON = _lexicon()


def speakable(t: str) -> str:
    """Final text for TTS: tidy + pronunciation respellings (lexicon.tsv)."""
    t = tidy(t)
    for rx, say in LEXICON:
        t = rx.sub(say, t)
    return t


def has_words(t: str) -> bool:
    return re.search(r"[A-Za-z]", t) is not None


def variants(raw: str):
    """[(variant_id or None, display_text)]; raises Unsupported for lines we should not read.

    display_text is tidied but not respelled (it is what the plugin matches against);
    call speakable() on it to get the TTS input."""
    if SKIP_MARKERS.search(raw):
        raise Unsupported("draft/obsolete marker")
    names = set(tokens(raw))
    unknown = names - KNOWN
    if unknown:
        raise Unsupported(",".join(sorted(unknown)))
    g_dims = [("f", 1), ("m", 0)] if names & {"mf", "rt_mf"} else [("", 1)]
    c_dims = [("0", 0), ("1", 1)] if "nc" in names else [("", 0)]
    seen = {}
    for (gid, g), (cid, c) in itertools.product(g_dims, c_dims):
        text = tidy(_render(raw, g, c))
        if text not in seen:
            seen[text] = gid + cid
    if len(seen) == 1:
        return [(None, next(iter(seen)))]
    return [(vid, text) for text, vid in seen.items()]


def _split_narr(raw: str):
    """[(is_narration, chunk)] by the {n}..{/n} markers (they do not nest)."""
    parts = []
    pos = 0
    for m in re.finditer(r"\{n\}(.*?)\{/n\}", raw, re.S):
        if m.start() > pos:
            parts.append((False, raw[pos:m.start()]))
        parts.append((True, m.group(1)))
        pos = m.end()
    if pos < len(raw):
        parts.append((False, raw[pos:]))
    return parts


def interstitial(raw: str):
    """For a line the game voices: (lead, trail) narration around the spoken words, or None.

    Actors read only the spoken part; the {n} stage direction before the first spoken words and
    after the last ones is ours. Middle spans are dropped (we never talk over an actor).
    Gender-variable spans use the female form; condition-variable spans are skipped."""
    if SKIP_MARKERS.search(raw):
        return None, None
    parts = _split_narr(raw)
    spoken = [i for i, (narr, ch) in enumerate(parts) if not narr and has_words(ANGLE.sub("", ch))]
    if not spoken:
        return None, None

    def render(chunks):
        if not chunks:
            return None
        txt = " ".join(chunks)
        names = set(tokens(txt))
        if names - KNOWN or "nc" in names:
            return None
        t = tidy(_render(txt, 1, 0))
        return t if has_words(t) else None

    lead = render([ch for narr, ch in parts[:spoken[0]] if narr])
    trail = render([ch for narr, ch in parts[spoken[-1] + 1:] if narr])
    return lead, trail
