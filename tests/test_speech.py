import numpy as np
import pytest

import articles2pod
from articles2pod import fetch_article, image_credit, parse_voice, pause_after


def test_single_voice():
    assert parse_voice("bf_emma") == [("bf_emma", 1.0)]


def test_blend_weights_are_normalised():
    assert parse_voice("af_heart:3, bf_emma:1") == [("af_heart", 0.75), ("bf_emma", 0.25)]


def test_unweighted_blend_is_even():
    assert parse_voice("af_heart,bf_emma") == [("af_heart", 0.5), ("bf_emma", 0.5)]


@pytest.mark.parametrize("spec", ["", "af_heart:0", "af_heart:x"])
def test_bad_voice(spec):
    with pytest.raises(ValueError):
        parse_voice(spec)


class Fixed:
    def uniform(self, low, high):
        return 1.0


def test_pauses():
    assert pause_after("Title, by Ann.", True, Fixed()) == 1.2
    assert pause_after("A heading", False, Fixed()) == 1.0
    assert pause_after("A sentence.", False, Fixed()) == 0.7
    assert pause_after("x" * 100, False, Fixed()) == 0.7


def test_pauses_vary_a_little():
    rng = np.random.default_rng(0)
    pauses = {pause_after("A sentence.", False, rng) for _ in range(5)}
    assert len(pauses) == 5 and all(0.59 < p < 0.81 for p in pauses)


@pytest.mark.parametrize("line", [
    "Featured Image: Master1305/Shutterstock. Source: Google.",
    "(Image credit: Getty Images)",
    "photo: Jane Doe",
    "Photo credits: Jane Doe",
])
def test_image_credit(line):
    assert image_credit(line)


@pytest.mark.parametrize("line", ["The photo: a blur.", "Featured images load lazily.", "",
                                  "Photo: " + "a long paragraph that only starts like a credit. " * 3])
def test_not_image_credit(line):
    assert not image_credit(line)


def fake_trafilatura(monkeypatch, text):
    monkeypatch.setattr(articles2pod.trafilatura, "fetch_url", lambda url: "<html></html>")
    monkeypatch.setattr(articles2pod.trafilatura, "extract", lambda html, **kw: text)
    monkeypatch.setattr(articles2pod.trafilatura, "extract_metadata", lambda html: None)


def test_fetch_article_drops_image_credits(monkeypatch):
    fake_trafilatura(monkeypatch, "Body.\nFeatured Image: X/Shutterstock.")
    assert fetch_article("https://example.com/a")[2] == "Body."


def test_fetch_article_of_only_image_credits_has_no_readable_text(monkeypatch):
    fake_trafilatura(monkeypatch, "Featured Image: X/Shutterstock.")
    with pytest.raises(RuntimeError, match="no readable text"):
        fetch_article("https://example.com/a")


def test_fetch_article_of_credits_between_blank_lines_has_no_readable_text(monkeypatch):
    fake_trafilatura(monkeypatch, "Photo: A.\n\nPhoto: B.\n\nPhoto: C.")
    with pytest.raises(RuntimeError, match="no readable text"):
        fetch_article("https://example.com/a")
