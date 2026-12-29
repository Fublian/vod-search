import pytest
from conftest import spoken

from app.transcript import FEWEST, MOST, split_line


@pytest.mark.parametrize("text", ["short one", "word " * 17, "word " * 100, "one two three, four five six. " * 12])
def test_lines_are_short_and_complete(text):
    segment = spoken(10, text.strip())
    lines = split_line(segment)
    assert " ".join(line["text"] for line in lines) == segment.text
    assert all(len(line["text"].split()) <= MOST + FEWEST for line in lines)
    assert lines[0]["start"] == 10 and lines[-1]["end"] == segment.end
    assert all(a["end"] <= b["start"] for a, b in zip(lines, lines[1:]))


def test_without_word_times():
    segment = spoken(10, "word " * 50)
    segment.words = []
    assert len(split_line(segment)) == 1
