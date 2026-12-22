"""Small, dependency-free language detection for English and German (enough to pick the NER model).
Counts very frequent function words."""
from __future__ import annotations

import re

_EN = set("the and of to in is for with on that this are be by as from or it not you your can at an "
          "must if when use only all which no was were has have will any each into than then there".split())
_DE = set("der die das und ist mit von zu den im für nicht sie des ein eine auf dem werden wird bei oder "
          "als auch sich nur wenn kann sind kein keine am zur zum vom beim durch über ohne nach gegen bis "
          "noch sehr hier".split())
_WORD = re.compile(r"[a-zäöüß]+")


def detect_language(text: str, sample: int = 20_000) -> str:
    """'en' or 'de'; 'unknown' for text too short to tell (an author line, a table cell); 'other' for
    longer text that is clearly neither (the French or Chinese pages of a multilingual manual)."""
    words = _WORD.findall(text[:sample].lower())
    en = sum(w in _EN for w in words)
    de = sum(w in _DE for w in words)
    if max(en, de) >= 3 or (max(en, de) >= 2 and min(en, de) == 0):  # short texts: two clear hits suffice
        return "de" if de > en else "en"
    return "unknown" if len(words) < 40 else "other"
