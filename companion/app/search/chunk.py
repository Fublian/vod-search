LENGTH = 45
STEP = 30


def make_chunks(segments) -> list[tuple[int, int]]:
    """(first, last) indexes of passages of about 45 s, one starting every 30 s."""
    chunks = []
    if not segments:
        return chunks
    at = segments[0].start
    while at <= segments[-1].start:
        inside = [i for i, s in enumerate(segments) if at <= s.start < at + LENGTH]
        # Skip a passage that adds nothing to the previous one.
        if inside and not (chunks and inside[-1] <= chunks[-1][1]):
            chunks.append((inside[0], inside[-1]))
        at += STEP
    return chunks
