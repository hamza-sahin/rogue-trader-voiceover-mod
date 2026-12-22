"""Split a line into pieces the speech model reads reliably.

Asked for a whole long line (300+ characters, ~20 s of speech) in one go, the model sometimes ends early and
drops the rest (2 of 16 long takes in one check). So long lines are voiced one group of sentences at a time, each group at most
MAX_CHARS, and played back to back. Quotes are re-balanced per piece, so a piece that starts or
ends inside someone's speech still reads as speech.
"""
import re

MAX_CHARS = 200     # ~14 s of speech at ~68 ms per character; whole lines up to here read fine
HARD_MAX = 240      # a single sentence longer than this is split at commas, semicolons or dashes

_SENT_END = re.compile(r'(?<=[.!?…])["”]?(?=\s+\S)')
_SOFT = re.compile(r'(?<=[,;:])\s+|\s+(?=[—–-]{1,2}\s)')
_QUOTES = '"“”'


def _sentences(text):
    out, start = [], 0
    for m in _SENT_END.finditer(text):
        end = m.end()
        out.append(text[start:end].strip())
        start = end
    out.append(text[start:].strip())
    return [s for s in out if s]


def _soft_split(sentence):
    """Break one over-long sentence at commas/semicolons/dashes into parts <= MAX_CHARS; a part still
    over HARD_MAX (no such marks) is cut at the space nearest its middle."""
    parts = [p for p in _SOFT.split(sentence) if p and p.strip()]
    groups = _group(parts, MAX_CHARS) if len(parts) > 1 else [sentence]
    out = []
    for g in groups:
        out.extend(_word_split(g) if len(g) > HARD_MAX else [g])
    return out


def _word_split(text):
    mid = len(text) // 2
    spaces = [i for i, ch in enumerate(text) if ch == " "]
    if not spaces:
        return [text]
    cut = min(spaces, key=lambda i: abs(i - mid))
    left, right = text[:cut].strip(), text[cut:].strip()
    return [p for half in (left, right) for p in (_word_split(half) if len(half) > HARD_MAX else [half])]


def _group(pieces, limit):
    groups, cur = [], ""
    for p in pieces:
        if cur and len(cur) + 1 + len(p) > limit:
            groups.append(cur)
            cur = p
        else:
            cur = f"{cur} {p}" if cur else p
    if cur:
        groups.append(cur)
    return groups


def segments(text, max_chars=MAX_CHARS):
    text = " ".join(text.split())
    if len(text) <= max_chars:
        return [text]
    pieces = []
    for s in _sentences(text):
        pieces.extend(_soft_split(s) if len(s) > HARD_MAX else [s])
    groups = _group(pieces, max_chars)
    # a very short last piece ("Gah!") reads better joined to the one before it
    if len(groups) > 1 and len(groups[-1]) < 25 and len(groups[-2]) + 1 + len(groups[-1]) <= HARD_MAX:
        groups[-2:] = [groups[-2] + " " + groups[-1]]
    out, inside = [], False
    for g in groups:
        n = sum(g.count(q) for q in _QUOTES)
        seg = g
        if inside and g[0] not in _QUOTES:
            seg = '"' + seg
        inside = inside != (n % 2 == 1)
        if inside:
            seg = seg + '"'
        out.append(seg)
    return out
