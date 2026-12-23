# PII detection evaluation

How well does the pipeline find personal data, and how much gets through?
Measured on 2026-12-23 with `en_core_web_sm` and `de_core_news_md` 3.8.0.

## Results

114 messages, 114 labelled values.

| Detector | Precision | Recall | F1 | Values leaked | Messages with a leak that reach the LLM | Clean messages with something masked |
|---|---|---|---|---|---|---|
| Rules only | 90.2% | 48.2% | 62.9% | 62/114 (54.4%) | 51/76 | 2/38 |
| Rules + English NER (before) | 50.6% | 76.3% | 60.8% | 20/114 (17.5%) | 17/76 | 18/38 |
| Rules + English and German NER (current) | 75.2% | 79.8% | 77.4% | 20/114 (17.5%) | 19/76 | 11/38 |

95% intervals for the current detector: precision 66.7% to 82.5%, recall 72.3%
to 86.8%, value leak rate 11.2% to 24.8%.

The model size and the handling of mixed text were chosen on the `dev` half. On
the `test` half (57 messages, 56 values):

| Detector | Precision | Recall | F1 | Values leaked | Clean messages with something masked |
|---|---|---|---|---|---|
| Before | 55.3% | 75.0% | 63.6% | 12/56 | 8/19 |
| Current | 72.1% | 78.6% | 75.2% | 10/56 | 5/19 |

By language, whole set:

| Language | Precision before | Precision now | Recall before | Recall now | Leaked before | Leaked now |
|---|---|---|---|---|---|---|
| English | 84.8% | 84.8% | 81.2% | 81.2% | 7/48 | 7/48 |
| German | 28.7% | 75.0% | 64.3% | 78.6% | 11/42 | 10/42 |
| Mixed | 65.6% | 61.3% | 87.5% | 79.2% | 2/24 | 3/24 |

Full scores per type: [`pii_full.json`](pii_full.json) (current),
[`pii_english_ner.json`](pii_english_ner.json) (before) and
[`pii_rules_only.json`](pii_rules_only.json).

## What the numbers say

1. **The German model fixed precision, not leakage.** The English model tagged
   ordinary German words as names ("Dauerkarte", "Guten Tag"). Most of that is
   gone, and names like "Tobias Reuter" are now found. But some of the old false
   alarms happened to cover real values, so the total number of leaks is the same.
2. **What leaks now is mostly addresses and unprefixed IDs.** Addresses are only
   caught by a German street suffix, so "Am Alten Markt 5" and "14 Birchwood
   Lane" get through. None of the IDs without a known prefix ("order number
   48291") was recognised as an ID.
3. **The safety gate adds little.** It runs the same detector a second time, so
   it is blind to the same values. It stopped 1 of the 20 messages with a leak.
   An independent second check would be needed for real defence in depth.
4. **Mixed text got slightly worse.** The set has only 24 values in mixed text,
   so this is within the noise, but one name ("Bilal Hussain") now leaks because
   its message is classified as German.
5. **Emails and phone numbers are solid.** Every one was found.

The "raw PII never reaches the LLM" guarantee therefore holds only for PII the
detector recognises.

## Method

- **Dataset:** [`data/pii_eval_set.jsonl`](../../data/pii_eval_set.jsonl), 76
  messages with PII and 38 without, in English, German and mixed text. Labels
  are inline: `I am {{NAME|Ana}} from {{CITY|Ulm}}`.
- **Labelling rules:** NAME excludes titles (Frau, Herr, Dr.). CITY is a place
  tied to a person, not a club or fixture ("Dortmund match"). IDs are labelled
  with or without a prefix.
- **Correct detection:** same type and an overlap (intersection over union) of
  at least 0.5, matched one to one. The "strict bounds" row needs exact
  boundaries.
- **Leak:** any letter or digit of a labelled value is still visible after
  masking. A name masked as a city is a detection error but not a leak.
- **Intervals:** bootstrap over whole messages, 2,000 rounds, fixed seed.
- **Splits:** `dev` and `test` are 57 messages each. Tune the detector on `dev`
  and report `test`.

## Limits

- The messages are invented and were written with AI assistance by someone who
  had read the detector's code. They are not real fan messages, and the labels
  have had no second annotator.
- The set is small, so read the intervals, not just the point values. Per-type
  scores rest on 6 to 38 values each.
- The `test` half is not fully blind: its errors were seen when the first version
  was measured. No rule was written for a specific message.

## Run it

From `backend/`:

```bash
uv run python -m spacy download en_core_web_sm
uv run python -m spacy download de_core_news_md
uv run python scripts/evaluate_pii.py                  # default detector
uv run python scripts/evaluate_pii.py --no-ner         # rules only
uv run python scripts/evaluate_pii.py --split dev --errors
```
