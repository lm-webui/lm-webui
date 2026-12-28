"""Search query hygiene — one home for cleaning/sanitizing a query before any provider sees it."""
from __future__ import annotations

import re

# Longest first: "search the web for" must win over "search for".
_SEARCH_PREFIXES = ("search the web for", "search the web", "search for", "look up", "google")

# Conversational filler that hurts recall — meaningful to a human, noise to an index. Deliberately
# small: over-stripping is worse than under-stripping, so only words that are never the subject of
# a query are listed. ("web" is not here — "web development" is a legitimate query.)
_STOPWORDS = frozenset((
    "a", "an", "about", "again", "and", "are", "can", "could", "do", "for", "give", "i", "is",
    "me", "now", "of", "on", "please", "tell", "the", "this", "to", "try", "up", "was", "what",
    "would", "you", "your",
))
_URL_RE = re.compile(r"https?://\S+")
# Tokens keep internal punctuation — "python 3.13", "C++", "gpt-4" are single units, and splitting
# on "." turns a version number into two useless tokens.
_TOKEN_RE = re.compile(r"[A-Za-z0-9][\w.+#-]*")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")

MAX_QUERY_LEN = 200


def finalize_query(text: str) -> str:
    """Single-line, control-char-free, length-capped query — applied to every query."""
    t = _CONTROL_RE.sub(" ", text or "")
    t = " ".join(t.split())
    return t[:MAX_QUERY_LEN].strip()


def sanitize_query(raw: str) -> str:
    """Pull a query out of whatever the model actually returned.

    Returns "" when nothing usable came back, which makes the caller fall back to
    clean_query — a failed rewrite must never cost the user their search.
    """
    lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    text = lines[0]
    # A label on its own line — "Here is the query:" — carries nothing; the query is the next one.
    if text.endswith(":") and len(lines) > 1:
        text = lines[1]
    # "Search query: X" — keep the part after the label. Split on ": " rather than ":" so a
    # search operator keeps its prefix: "site:docs.python.org ..." has no space after the colon
    # and is all query, while a label always does.
    if ": " in text:
        head, _, tail = text.partition(": ")
        if len(head) <= 20 and tail.strip():
            text = tail.strip()
    text = text.strip().strip('"\'`“”').strip().rstrip(".").strip()
    # A paragraph back means it ignored the instruction and answered instead.
    if not text or len(text) > 200:
        return ""
    return finalize_query(text)


def clean_query(message: str) -> str:
    """Reduce a chat sentence to something worth sending to a search engine.

    'can you search the web for the latest news about python 3.13?' → 'latest news python 3.13'.

    URLs are pulled out first and re-appended, because they are usually the subject of the query
    and the tokenizer would otherwise chew through their punctuation.
    """
    q = (message or "").strip()
    urls = _URL_RE.findall(q)
    prose = _URL_RE.sub(" ", q)

    # Anywhere, not just at the start: "can you search the web for X" is the common phrasing.
    low = prose.lower()
    for p in _SEARCH_PREFIXES:
        i = low.find(p)
        if i != -1:
            prose = prose[:i] + " " + prose[i + len(p):]
            break

    kept = [t for t in (w.rstrip(".") for w in _TOKEN_RE.findall(prose))
            if t and t.lower() not in _STOPWORDS]
    # All filler: search the original rather than nothing — an empty query is always wrong.
    if not kept and not urls:
        return finalize_query(q)
    return finalize_query(" ".join(kept + urls))
