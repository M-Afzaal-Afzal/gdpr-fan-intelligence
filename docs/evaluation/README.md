# PII detection evaluation

How well does the pipeline find personal data, and how much gets through?
Measured on 2026-12-23 with `en_core_web_sm` 3.8.0.

## Results

114 messages, 114 labelled values.

| Detector | Precision | Recall | F1 | Values leaked | Messages with a leak that reach the LLM | Clean messages with something masked |
|---|---|---|---|---|---|---|
| Rules only | 90.2% | 48.2% | 62.9% | 62/114 (54.4%) | 51/76 | 2/38 |
| Rules + Presidio NER (default) | 50.6% | 76.3% | 60.8% | 20/114 (17.5%) | 17/76 | 18/38 |

95% intervals for the default detector: precision 41.6% to 59.5%, recall 67.3%
to 84.7%, value leak rate 10.5% to 25.3%.

Default detector by language:

| Language | Precision | Recall | F1 | Values leaked |
|---|---|---|---|---|
| English | 84.8% | 81.2% | 83.0% | 7/48 |
| German | 28.7% | 64.3% | 39.7% | 11/42 |
| Mixed | 65.6% | 87.5% | 75.0% | 2/24 |

Full scores per type: [`pii_full.json`](pii_full.json) and
[`pii_rules_only.json`](pii_rules_only.json).

## What the numbers say

1. **German is the weak spot.** The NER model is English only. On German text it
   tags ordinary words as names ("Dauerkarte", "Guten Tag", "Ich bin
   Vegetarier"), so precision drops to 28.7%, and it still misses real names
   ("Tobias Reuter", "Gisela").
2. **The safety gate adds little.** It runs the same detector a second time, so
   it is blind to the same values. It stopped 2 of the 19 messages with a leak.
   An independent second check would be needed for real defence in depth.
3. **Prefixed IDs, emails and phone numbers are solid.** Every email and phone
   number was found. None of the IDs without a known prefix ("order number
   48291") was recognised as an ID.
4. **Addresses are only caught by street suffix.** "Am Alten Markt 5",
   "Bahnhofstr. 3" and all English addresses without such a suffix leak.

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
- The results above cover both splits because nothing had been tuned yet.

## Run it

From `backend/`:

```bash
uv run python -m spacy download en_core_web_sm
uv run python scripts/evaluate_pii.py                  # default detector
uv run python scripts/evaluate_pii.py --no-ner         # rules only
uv run python scripts/evaluate_pii.py --split dev --errors
```
