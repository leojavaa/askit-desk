"""Split one page or unpaginated article into bounded passages for retrieval."""

from collections.abc import Iterator
import re

MAX_CHUNK_CHARS = 800
# Try progressively smaller boundaries only when a passage exceeds the limit.
_BOUNDARIES = (r"\n\s*\n", r"(?<=[.!?])\s+", r"\s+")


def split_passages(text: str, boundaries: tuple[str, ...] = _BOUNDARIES) -> Iterator[str]:
    text = text.strip()
    if not text:
        return
    if len(text) <= MAX_CHUNK_CHARS:
        yield " ".join(text.split())
        return
    if not boundaries:
        # An unbroken token, for example a long identifier.
        for start in range(0, len(text), MAX_CHUNK_CHARS):
            yield text[start:start + MAX_CHUNK_CHARS]
        return

    pending = ""
    for part in re.split(boundaries[0], text):
        if pending and len(pending) + 1 + len(part) > MAX_CHUNK_CHARS:
            yield " ".join(pending.split())
            pending = ""
        if len(part) > MAX_CHUNK_CHARS:
            yield from split_passages(part, boundaries[1:])
        else:
            pending = f"{pending} {part}".strip()
    if pending:
        yield " ".join(pending.split())
