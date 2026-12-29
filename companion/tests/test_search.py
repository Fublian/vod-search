import pytest
from conftest import spoken


def test_jumps_to_the_word_not_the_sentence(video, find):
    r = find(video(spoken(100, "well I was thinking about the gpu today")), "GPU")
    assert r["outcome"] == "found"
    assert r["results"][0]["start"] == 103
    assert r["results"][0]["seek_to"] == 93
    assert r["results"][0]["quotes"][0]["start"] == 103


def test_finds_other_forms_of_the_word(video, find):
    assert find(video(spoken(10, "the election is over")), "elections")["outcome"] == "found"


@pytest.mark.parametrize("heard, wanted", [("altmen", "altman"), ("nvidea", "nvidia"), ("malenya", "malenia"),
                                           ("mine craft", "minecraft")])
def test_finds_misheard_names(video, find, heard, wanted):
    r = find(video(spoken(10, f"so {heard} was there")), wanted)
    assert r["outcome"] == "possible"
    assert r["results"][0]["match"] == "close_spelling"
    assert r["results"][0]["start"] == 10.5


def test_ordinary_words_are_not_misspellings(video, find):
    assert find(video(spoken(10, "that is much better")), "letter")["outcome"] == "not_found"


def test_absent_subject(video, find):
    r = find(video(spoken(10, "we play a game")), "politics")
    assert r["outcome"] == "not_found" and r["results"] == []


def test_all_words_needed_but_may_be_in_different_sentences(video, find):
    v = video(spoken(10, "these graphics things"), spoken(20, "the cards are expensive"),
              spoken(500, "he plays cards"))
    r = find(v, "graphics cards")
    assert [x["start"] for x in r["results"]] == [10.5]


def test_words_far_apart_do_not_match(video, find):
    assert find(video(spoken(10, "graphics"), spoken(100, "cards")), "graphics cards")["outcome"] == "not_found"


def test_nearby_mentions_are_one_discussion(video, find):
    r = find(video(spoken(10, "gpu"), spoken(95, "gpu"), spoken(300, "gpu")), "gpu")
    assert [(x["start"], x["times_said"]) for x in r["results"]] == [(10, 2), (300, 1)]


def test_only_this_video(video, find):
    video(spoken(10, "gpu"), site_id="2")
    assert find(video(spoken(10, "nothing")), "gpu")["outcome"] == "not_found"


@pytest.mark.parametrize("query", ['"', 'gpu"', "gpu*", "NOT", "a OR b", "text:gpu", "c++", "it's", "(", "ü"])
def test_odd_queries_do_not_crash(video, find, query):
    v = video(spoken(10, "the gpu"))
    try:
        find(v, query)
    except ValueError as e:
        assert "Type a subject" in str(e)


def test_possessive_and_question(video, find):
    v = video(spoken(10, "I love nvidia"))
    assert find(v, "what did he say about Nvidia's?")["outcome"] == "found"


def test_a_mention_is_counted_once(video, find):
    r = find(video(spoken(10, "in minecraft today")), "minecraft")
    assert r["results"][0]["times_said"] == 1


def test_two_ordinary_words_are_not_a_name(video, find):
    assert find(video(spoken(10, "one letter word")), "letterboxd")["outcome"] == "not_found"


def test_long_sentence_is_quoted_around_the_match(video, find):
    v = video(spoken(10, " ".join(["blah"] * 60 + ["gpu"] + ["blah"] * 60)))
    quote = find(v, "gpu")["results"][0]["quotes"][0]["text"]
    assert "gpu" in quote and len(quote.split()) == 30
    assert quote.startswith("...") and quote.endswith("...")


def test_no_sentence_is_quoted_twice(video, find):
    v = video(spoken(10, "one good weezer album"), spoken(13, "third best weezer album"),
              spoken(16, "anyway moving on"), spoken(19, "more weezer talk"))
    quotes = " | ".join(q["text"] for q in find(v, "weezer")["results"][0]["quotes"])
    for text in ("one good", "third best", "anyway moving on", "more weezer"):
        assert quotes.count(text) == 1
