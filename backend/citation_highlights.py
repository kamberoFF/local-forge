import re
import unicodedata
from collections.abc import Iterator

from document_text_boundaries import (
    LIST_PREFIX,
    LIST_START,
    PARAGRAPH_BREAK,
    SENTENCE_END,
)

_WORDS = re.compile(r"[^\W_]+(?:[-‐‑][^\W_]+)*")
_STOP_WORDS = frozenset(
    """
    a an and are as at be by can could did do does for from had has have how in is it
    of on or should that the their these they this those to was were what when where
    which who will with would
    а ако без в във да за и или как каква какви какво какъв кога къде кой колко
    ли на над от по под при са се със с това че
    """.split()
)
_BLOCK_BREAK = re.compile(rf"{PARAGRAPH_BREAK.pattern}|\r?\n(?={LIST_PREFIX})")


def _terms(text: str) -> list[str]:
    words = _WORDS.findall(unicodedata.normalize("NFKC", text).casefold())
    return [word for word in words if word not in _STOP_WORDS]


def _block_sentences(
    text: str, start: int, end: int
) -> Iterator[tuple[int, int, bool]]:
    marker = LIST_START.match(text, start, end)
    body_start = marker.end() if marker else start
    for boundary in SENTENCE_END.finditer(text, body_start, end):
        yield start, boundary.end(), True
        start = boundary.end()
    if start < end:
        # A chunk can end in the middle of a wrapped sentence.
        yield start, end, end < len(text)


def _sentences(text: str) -> Iterator[tuple[int, int, bool]]:
    start = 0
    for boundary in _BLOCK_BREAK.finditer(text):
        yield from _block_sentences(text, start, boundary.start())
        start = boundary.end()
    yield from _block_sentences(text, start, len(text))


def select_highlight(question: str, text: str) -> tuple[int, int] | None:
    """Return a unique supporting sentence's half-open offsets within a chunk."""
    terms = _terms(question)
    question_words = set(terms)
    if len(question_words) < 2:
        return None

    question_pairs = set(zip(terms, terms[1:]))
    best_score = (0, 0)
    best_range = None
    for start, end, closed in _sentences(text):
        sentence = text[start:end]
        words = _terms(LIST_START.sub("", sentence, count=1))
        overlap = len(question_words.intersection(words))
        if overlap < 2:
            continue

        # Adjacent terms can disambiguate sentences sharing the same vocabulary.
        score = (overlap, len(question_pairs.intersection(zip(words, words[1:]))))
        if score > best_score:
            best_score = score
            best_range = None
            if closed:
                best_range = (
                    end - len(sentence.lstrip()),
                    start + len(sentence.rstrip()),
                )
        elif score == best_score:
            best_range = None

    return None if best_range == (0, len(text)) else best_range
