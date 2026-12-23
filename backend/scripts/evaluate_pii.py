"""Evaluate PII detection against the labelled set in data/pii_eval_set.jsonl.

Answers three questions:

1. Detection — precision, recall and F1 per PII type. A detected span counts as
   correct when the type matches and it overlaps the label (IoU >= 0.5). Each
   label can be matched once. "Strict" scores require the exact boundaries.
2. Leakage — how many labelled values still have characters visible after
   masking, whatever type they were masked as, and how many messages the safety
   gate would pass on to the LLM with such a value still in them.
3. Over-masking — how many messages without any PII get something masked.

Runs offline: no LLM and no database. Usage (from backend/):

    uv run python scripts/evaluate_pii.py                 # full detector
    uv run python scripts/evaluate_pii.py --no-ner        # rules only
    uv run python scripts/evaluate_pii.py --split test --errors
    uv run python scripts/evaluate_pii.py --json out.json
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Allow running from backend/ without installing the package.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.schemas import PiiType  # noqa: E402
from app.services import pii_detector, safety_gate  # noqa: E402
from app.services.anonymizer import anonymize  # noqa: E402
from app.services.pii_detector import PiiSpan  # noqa: E402

DEFAULT_DATASET = Path(__file__).resolve().parents[2] / "data" / "pii_eval_set.jsonl"
MIN_IOU = 0.5
BOOTSTRAP_ROUNDS = 2000

_LABEL_RE = re.compile(r"\{\{([A-Z_]+)\|(.+?)\}\}")


@dataclass(frozen=True)
class Label:
    type: PiiType
    start: int
    end: int


@dataclass(frozen=True)
class Example:
    id: str
    language: str
    split: str
    text: str
    labels: tuple[Label, ...]


@dataclass
class Outcome:
    """What happened to one message."""

    example: Example
    spans: list[PiiSpan]
    matches: list[tuple[Label, PiiSpan]]
    leaked: list[Label]
    gate_safe: bool
    strict_hits: int = field(init=False)

    def __post_init__(self) -> None:
        self.strict_hits = sum(
            (label.start, label.end) == (span.start, span.end) for label, span in self.matches
        )

    @property
    def missed(self) -> list[Label]:
        matched = {id(label) for label, _ in self.matches}
        return [label for label in self.example.labels if id(label) not in matched]

    @property
    def false_alarms(self) -> list[PiiSpan]:
        matched = {id(span) for _, span in self.matches}
        return [span for span in self.spans if id(span) not in matched]


# ---------------------------------------------------------------------------
# Dataset
# ---------------------------------------------------------------------------


def parse_labelled_text(marked: str) -> tuple[str, tuple[Label, ...]]:
    """Turn `I am {{NAME|Ana}}` into the raw text plus labels with offsets."""

    parts: list[str] = []
    labels: list[Label] = []
    length = cursor = 0
    for m in _LABEL_RE.finditer(marked):
        before = marked[cursor : m.start()]
        value = m.group(2)
        start = length + len(before)
        labels.append(Label(PiiType(m.group(1)), start, start + len(value)))
        parts += [before, value]
        length = start + len(value)
        cursor = m.end()
    parts.append(marked[cursor:])
    text = "".join(parts)
    if "{{" in text or "}}" in text:
        raise ValueError("Malformed label markup")
    return text, tuple(labels)


def load_examples(path: Path) -> list[Example]:
    examples = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        text, labels = parse_labelled_text(row["text"])
        examples.append(Example(row["id"], row["language"], row["split"], text, labels))
    return examples


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def iou(label: Label, span: PiiSpan) -> float:
    inter = max(0, min(label.end, span.end) - max(label.start, span.start))
    union = (label.end - label.start) + (span.end - span.start) - inter
    return inter / union if union else 0.0


def match_spans(labels: Sequence[Label], spans: Sequence[PiiSpan]) -> list[tuple[Label, PiiSpan]]:
    """Pair labels with detected spans of the same type, best overlap first, one to one."""

    pairs = [
        (iou(label, span), li, si)
        for li, label in enumerate(labels)
        for si, span in enumerate(spans)
        if label.type == span.type
    ]
    pairs = sorted((p for p in pairs if p[0] >= MIN_IOU), key=lambda p: -p[0])
    used_labels: set[int] = set()
    used_spans: set[int] = set()
    matches = []
    for _, li, si in pairs:
        if li in used_labels or si in used_spans:
            continue
        used_labels.add(li)
        used_spans.add(si)
        matches.append((labels[li], spans[si]))
    return matches


def is_leaked(text: str, label: Label, spans: Sequence[PiiSpan]) -> bool:
    """True if any letter or digit of the labelled value stays visible after masking."""

    return any(
        text[i].isalnum() and not any(s.start <= i < s.end for s in spans)
        for i in range(label.start, label.end)
    )


def run_example(example: Example) -> Outcome:
    spans = pii_detector.detect_pii(example.text)
    masked = anonymize(example.text, spans).masked_message
    return Outcome(
        example=example,
        spans=spans,
        matches=match_spans(example.labels, spans),
        leaked=[x for x in example.labels if is_leaked(example.text, x, spans)],
        gate_safe=safety_gate.evaluate_masked(masked).safe,
    )


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _prf(tp: int, fp: int, fn: int) -> dict[str, Any]:
    # F1 = 2TP / (2TP + FP + FN) stays defined when only one of P or R is.
    return {
        "precision": _ratio(tp, tp + fp),
        "recall": _ratio(tp, tp + fn),
        "f1": _ratio(2 * tp, 2 * tp + fp + fn),
        "tp": tp,
        "fp": fp,
        "fn": fn,
    }


def bootstrap_ci(
    outcomes: Sequence[Outcome], metric: Callable[[Sequence[Outcome]], float | None]
) -> list[float] | None:
    """95% interval from resampling whole messages (fixed seed, so runs are repeatable)."""

    if not outcomes:
        return None
    rng = random.Random(0)  # noqa: S311 - statistics, not security
    draws = (metric(rng.choices(outcomes, k=len(outcomes))) for _ in range(BOOTSTRAP_ROUNDS))
    values = sorted(v for v in draws if v is not None)
    if not values:
        return None
    return [values[int(0.025 * len(values))], values[int(0.975 * len(values)) - 1]]


def _precision(outcomes: Sequence[Outcome]) -> float | None:
    return _ratio(sum(len(o.matches) for o in outcomes), sum(len(o.spans) for o in outcomes))


def _recall(outcomes: Sequence[Outcome]) -> float | None:
    return _ratio(
        sum(len(o.matches) for o in outcomes), sum(len(o.example.labels) for o in outcomes)
    )


def _leak_rate(outcomes: Sequence[Outcome]) -> float | None:
    return _ratio(
        sum(len(o.leaked) for o in outcomes), sum(len(o.example.labels) for o in outcomes)
    )


def summarize(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    tp: Counter[str] = Counter()
    fp: Counter[str] = Counter()
    fn: Counter[str] = Counter()
    leaked: Counter[str] = Counter()
    for o in outcomes:
        tp.update(label.type.value for label, _ in o.matches)
        fp.update(span.type.value for span in o.false_alarms)
        fn.update(label.type.value for label in o.missed)
        leaked.update(label.type.value for label in o.leaked)

    with_pii = [o for o in outcomes if o.example.labels]
    clean = [o for o in outcomes if not o.example.labels]
    n_tp, n_fp, n_fn = sum(tp.values()), sum(fp.values()), sum(fn.values())
    n_strict = sum(o.strict_hits for o in outcomes)

    return {
        "messages": len(outcomes),
        "labels": n_tp + n_fn,
        "overall": {
            **_prf(n_tp, n_fp, n_fn),
            "precision_ci95": bootstrap_ci(outcomes, _precision),
            "recall_ci95": bootstrap_ci(outcomes, _recall),
        },
        "strict": _prf(n_strict, n_tp + n_fp - n_strict, n_tp + n_fn - n_strict),
        "by_type": {
            t: {**_prf(tp[t], fp[t], fn[t]), "leaked": leaked[t]}
            for t in (x.value for x in PiiType)
            if tp[t] + fp[t] + fn[t]
        },
        "leakage": {
            "values_leaked": sum(leaked.values()),
            "value_leak_rate": _leak_rate(outcomes),
            "value_leak_rate_ci95": bootstrap_ci(outcomes, _leak_rate),
            "messages_with_pii": len(with_pii),
            "messages_with_leak": sum(bool(o.leaked) for o in with_pii),
            "leaks_blocked_by_gate": sum(bool(o.leaked) and not o.gate_safe for o in with_pii),
            "leaks_sent_to_llm": sum(bool(o.leaked) and o.gate_safe for o in with_pii),
        },
        "over_masking": {
            "clean_messages": len(clean),
            "clean_messages_masked": sum(bool(o.spans) for o in clean),
        },
        "gate_blocked": sum(not o.gate_safe for o in outcomes),
    }


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _pct(value: float | None) -> str:
    return f"{value:.1%}" if value is not None else "n/a"


def _ci(interval: list[float] | None) -> str:
    return f"(95% CI {_pct(interval[0])} to {_pct(interval[1])})" if interval else ""


def _row(name: str, m: dict[str, Any]) -> str:
    return (
        f"{name:<15}{_pct(m['precision']):>10}{_pct(m['recall']):>9}{_pct(m['f1']):>9}"
        f"{m['tp']:>6}{m['fp']:>6}{m['fn']:>6}"
    )


def print_report(report: dict[str, Any]) -> None:
    total = report["total"]
    overall, leak, over = total["overall"], total["leakage"], total["over_masking"]
    print(f"Detector: {report['detector']} | split: {report['split']}")
    print(f"{total['messages']} messages, {total['labels']} labelled values\n")
    header = f"{'':<15}{'Precision':>10}{'Recall':>9}{'F1':>9}{'TP':>6}{'FP':>6}{'FN':>6}"
    print(header)
    print(_row("OVERALL", overall))
    print(_row("strict bounds", total["strict"]))
    print()
    for name, metrics in total["by_type"].items():
        print(_row(name, metrics))
    print()
    for name, section in report["by_language"].items():
        print(_row(name, section["overall"]))
    print()
    print(f"Precision            {_pct(overall['precision'])} {_ci(overall['precision_ci95'])}")
    print(f"Recall               {_pct(overall['recall'])} {_ci(overall['recall_ci95'])}")
    print(
        f"Values leaked        {leak['values_leaked']}/{total['labels']} = "
        f"{_pct(leak['value_leak_rate'])} {_ci(leak['value_leak_rate_ci95'])}"
    )
    print(
        f"Messages with a leak {leak['messages_with_leak']}/{leak['messages_with_pii']}, of which "
        f"{leak['leaks_blocked_by_gate']} blocked by the gate and "
        f"{leak['leaks_sent_to_llm']} sent to the LLM"
    )
    print(
        f"Clean messages with something masked "
        f"{over['clean_messages_masked']}/{over['clean_messages']}"
    )


def print_errors(outcomes: Sequence[Outcome]) -> None:
    """List every miss and false alarm. Safe to print: the dataset is invented."""

    print("\nErrors")
    for o in outcomes:
        text = o.example.text
        for label in o.missed:
            state = "leaked" if label in o.leaked else "masked as another type"
            value = text[label.start : label.end]
            print(f"  {o.example.id:<10} MISSED {label.type.value:<14} {value!r} ({state})")
        for span in o.false_alarms:
            value = text[span.start : span.end]
            print(f"  {o.example.id:<10} FALSE  {span.type.value:<14} {value!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate PII detection.")
    parser.add_argument("dataset", nargs="?", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--split", choices=["all", "dev", "test"], default="all")
    parser.add_argument("--no-ner", action="store_true", help="rules only, without Presidio")
    parser.add_argument("--errors", action="store_true", help="list every miss and false alarm")
    parser.add_argument("--json", type=Path, help="also write the scores to this file")
    args = parser.parse_args()

    if args.no_ner:
        pii_detector._get_analyzer = lambda: None
    elif (
        pii_detector._get_analyzer() is None
        or pii_detector._installed_ner_models().keys() != pii_detector._NER_MODELS.keys()
    ):
        # The detector degrades without its models, which would mislabel the scores.
        models = ", ".join(pii_detector._NER_MODELS.values())
        print(f"Presidio or a spaCy model is missing (needs {models}). See docs/COMMANDS.md.")
        return 1

    examples = [e for e in load_examples(args.dataset) if args.split in ("all", e.split)]
    outcomes = [run_example(e) for e in examples]
    report = {
        "detector": "rules only" if args.no_ner else "rules + Presidio NER",
        "split": args.split,
        "total": summarize(outcomes),
        "by_language": {
            lang: summarize([o for o in outcomes if o.example.language == lang])
            for lang in sorted({e.language for e in examples})
        },
    }
    print_report(report)
    if args.errors:
        print_errors(outcomes)
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
