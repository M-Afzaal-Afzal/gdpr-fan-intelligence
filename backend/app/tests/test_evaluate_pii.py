"""Tests for the PII evaluation scorer and its labelled dataset."""

from __future__ import annotations

import pytest

from app.schemas import PiiType
from app.services.pii_detector import PiiSpan
from scripts.evaluate_pii import (
    DEFAULT_DATASET,
    Example,
    Label,
    Outcome,
    is_leaked,
    load_examples,
    match_spans,
    parse_labelled_text,
    summarize,
)


def _span(ptype: PiiType, start: int, end: int) -> PiiSpan:
    return PiiSpan(type=ptype, start=start, end=end, confidence=1.0)


def _outcome(text: str, labels: list[Label], spans: list[PiiSpan], gate_safe: bool) -> Outcome:
    return Outcome(
        example=Example("x", "en", "dev", text, tuple(labels)),
        spans=spans,
        matches=match_spans(labels, spans),
        leaked=[x for x in labels if is_leaked(text, x, spans)],
        gate_safe=gate_safe,
    )


def test_parse_labelled_text_gives_correct_offsets():
    text, labels = parse_labelled_text("I am {{NAME|Ana Ruiz}} from {{CITY|Ulm}}.")
    assert text == "I am Ana Ruiz from Ulm."
    assert [(x.type, text[x.start : x.end]) for x in labels] == [
        (PiiType.NAME, "Ana Ruiz"),
        (PiiType.CITY, "Ulm"),
    ]


def test_parse_labelled_text_rejects_broken_markup():
    with pytest.raises(ValueError, match="Malformed"):
        parse_labelled_text("I am {{NAME Ana}}")


def test_match_requires_same_type_and_enough_overlap():
    label = Label(PiiType.NAME, 0, 10)
    assert match_spans([label], [_span(PiiType.CITY, 0, 10)]) == []
    assert match_spans([label], [_span(PiiType.NAME, 0, 4)]) == []
    # A span that swallows the whole message must not count as a good detection.
    assert match_spans([label], [_span(PiiType.NAME, 0, 60)]) == []
    assert len(match_spans([label], [_span(PiiType.NAME, 0, 8)])) == 1


def test_match_is_one_to_one():
    label = Label(PiiType.NAME, 0, 10)
    exact, near = _span(PiiType.NAME, 0, 10), _span(PiiType.NAME, 0, 9)
    assert match_spans([label], [near, exact]) == [(label, exact)]


def test_leak_ignores_type_but_not_uncovered_characters():
    text = "Ana Ruiz"
    label = Label(PiiType.NAME, 0, 8)
    assert not is_leaked(text, label, [_span(PiiType.CITY, 0, 8)])
    assert is_leaked(text, label, [_span(PiiType.NAME, 0, 3)])
    # Only the space between the two spans is visible, which reveals nothing.
    assert not is_leaked(text, label, [_span(PiiType.NAME, 0, 3), _span(PiiType.NAME, 4, 8)])


def test_summarize_counts_errors_and_gate_outcomes():
    ana = Label(PiiType.NAME, 0, 3)
    report = summarize(
        [
            _outcome("Ana here", [ana], [_span(PiiType.NAME, 0, 3)], gate_safe=True),
            _outcome("Ana here", [ana], [], gate_safe=True),
            _outcome("Ana here", [ana], [], gate_safe=False),
            _outcome("Gate C", [], [_span(PiiType.NAME, 0, 4)], gate_safe=True),
        ]
    )
    assert (report["overall"]["tp"], report["overall"]["fp"], report["overall"]["fn"]) == (1, 1, 2)
    assert report["overall"]["precision"] == pytest.approx(1 / 2)
    assert report["overall"]["recall"] == pytest.approx(1 / 3)
    assert report["leakage"]["values_leaked"] == 2
    assert report["leakage"]["leaks_blocked_by_gate"] == 1
    assert report["leakage"]["leaks_sent_to_llm"] == 1
    assert report["over_masking"] == {"clean_messages": 1, "clean_messages_masked": 1}


def test_dataset_is_well_formed():
    examples = load_examples(DEFAULT_DATASET)
    assert len({e.id for e in examples}) == len(examples)
    assert {e.language for e in examples} == {"en", "de", "mixed"}
    assert {e.split for e in examples} == {"dev", "test"}
    assert {x.type for e in examples for x in e.labels} == set(PiiType)
    for e in examples:
        for x in e.labels:
            assert e.text[x.start : x.end].strip() == e.text[x.start : x.end]
