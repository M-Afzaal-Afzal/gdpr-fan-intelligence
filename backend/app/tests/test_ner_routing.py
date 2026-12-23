"""Tests for choosing the NER model by message language (no models needed)."""

from __future__ import annotations

import pytest

from app.services.pii_detector import _ner_languages


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Ich heiße Tobias Reuter und möchte meine Mitgliedschaft kündigen.", ["de"]),
        ("I would like to transfer my ticket to Ahmed.", ["en"]),
        ("Hi, ich bin Nadine and my booking ist weg, please help.", ["en", "de"]),
        ("Regards, Daniel Osei", ["en"]),
    ],
)
def test_ner_languages_follow_the_message(text: str, expected: list[str]):
    assert _ner_languages(text, ["en", "de"]) == expected


def test_ner_languages_fall_back_to_the_installed_model():
    """Without the German model, German text still gets some NER instead of none."""

    assert _ner_languages("Ich heiße Tobias Reuter und bin aus Ulm.", ["en"]) == ["en"]
