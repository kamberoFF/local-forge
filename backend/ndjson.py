from collections.abc import AsyncIterator


class NdjsonLimitError(Exception):
    pass


async def bounded_records(
    fragments: AsyncIterator[bytes], *, record_limit: int, stream_limit: int
) -> AsyncIterator[bytes]:
    """Split bytes at LF and check both limits before extending the record buffer."""
    pending = bytearray()
    remaining = stream_limit
    async for fragment in fragments:
        start = 0
        while start < len(fragment):
            newline = fragment.find(b"\n", start)
            end = len(fragment) if newline == -1 else newline
            remaining -= end - start + (newline != -1)
            if remaining < 0 or len(pending) + end - start > record_limit:
                raise NdjsonLimitError
            pending.extend(fragment[start:end])
            if newline == -1:
                break
            yield bytes(pending)
            pending.clear()
            start = newline + 1
    if pending:
        yield bytes(pending)
