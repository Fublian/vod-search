"""Turns single spoken words into discussions."""

TOGETHER = 30  # the words of a subject must be this close together, in seconds


def matches(hits, term_count) -> list[tuple[float, int, str]]:
    """(time, segment, match) for each place where all words of the subject are said close together."""
    hits = sorted(hits, key=lambda h: h.start)
    found = {}
    for i, hit in enumerate(hits):
        near = [h for h in hits[i:] if h.start - hit.start <= TOGETHER]
        if len({h.term for h in near}) < term_count:
            continue
        exact = len({h.term for h in near if not h.close}) == term_count
        # Mark only the shortest run that is complete, not everything within 30 s.
        seen, run = set(), []
        for h in near:
            if h.close and exact:
                continue
            seen.add(h.term)
            run.append(h)
            if len(seen) == term_count:
                break
        for h in run:
            if exact or (h.start, h.segment) not in found:
                found[(h.start, h.segment)] = "word" if exact else "close_spelling"
    return sorted((start, segment, match) for (start, segment), match in found.items())


def group(found, gap) -> list[list]:
    groups = []
    for match in found:
        if groups and match[0] - groups[-1][-1][0] < gap:
            groups[-1].append(match)
        else:
            groups.append([match])
    return groups
