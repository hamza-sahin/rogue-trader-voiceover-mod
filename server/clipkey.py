"""Clip naming and text normalization shared with the plugin (plugin/LineIndex.cs).

Keep words() identical to LineIndex.Words(): the plugin picks a variant of a variable line by
comparing these word lists against the text the game rendered.
"""
from __future__ import annotations

import re

_TAGS = re.compile(r"<[^>]*>|\{[^}]*\}")
_NONWORD = re.compile(r"[^a-z0-9']+")


def words(text: str) -> list[str]:
    t = _TAGS.sub(" ", text or "").lower().replace("’", "'")
    t = _NONWORD.sub(" ", t).strip()
    return t.split(" ") if t else []


def clip_name(key: str, variant: str | None = None, part: str | None = None) -> str:
    """key, key~variant, key@L / key@T."""
    if part:
        return f"{key}@{part}"
    if variant:
        return f"{key}~{variant}"
    return key
