"""Decide whether a quoted passage really appears in a document's text."""
import re
import unicodedata

MIN_CHARS = 20
_GAP = re.compile(r"\s*(?:\[\s*(?:\.\.\.|…)\s*\]|\.\.\.|…)\s*")
_DROP = re.compile(r"[\s\-\u00ad\u200b\u2010-\u2015\u2212]+")
_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201b": "'", "\u201c": '"', "\u201d": '"', "\u201e": '"',
                         "\u00ab": '"', "\u00bb": '"', "\u2032": "'", "\u2033": '"'})


def squash(text):
    """Ignore case, spacing, line-break hyphens and quote style. Words, digits and order still count."""
    return _DROP.sub("", unicodedata.normalize("NFKC", text or "").translate(_QUOTES)).casefold()


def find(passage, text):
    """Return (found, page). Pages are split on form feeds; page is None for unpaged text.

    An ellipsis in the passage marks an omission: each part must appear, in order.
    """
    parts = [squash(p) for p in _GAP.split(passage or "")]
    parts = [p for p in parts if p]
    if not parts or sum(map(len, parts)) < MIN_CHARS or any(len(p) < 8 for p in parts):
        return False, None
    pages = [squash(p) for p in (text or "").split("\f")]
    whole, pos, first = "".join(pages), 0, None
    for p in parts:
        at = whole.find(p, pos)
        if at < 0:
            return False, None
        first = at if first is None else first
        pos = at + len(p)
    if len(pages) < 2:
        return True, None
    seen = 0
    for n, page in enumerate(pages, 1):
        seen += len(page)
        if first < seen:
            return True, n
    return True, None


def too_short(passage):
    return len(squash(passage)) < MIN_CHARS
