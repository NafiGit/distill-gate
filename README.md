# distill-gate

## The problem

Fine-tuning datasets are assembled from many places: hand-written examples, exports, scraped text and outputs from other models. Once rows are merged, it is hard to tell which came from where. Public disputes about model distillation show why that matters: a team may be asked what it trained on and whether it was allowed to use it.

distill-gate is a CI check that stops rows with unclear provenance before they reach a training run. It is a single Python file with no dependencies, plus `index.html` for trying the same rules on pasted rows.

## What it checks

| Rule | A row is flagged when |
| --- | --- |
| `missing-provenance` | it has no `source` and no `license` or `terms` |
| `denied-teacher` | `teacher_model` contains a `--deny-teacher` value (case-insensitive) |
| `synthetic-without-permission` | `synthetic` is set or `teacher_model` is present, and `permission` is not granted |
| `trace-without-source` | a reasoning or trace field is non-empty and there is no `source` |
| `duplicate-row` | its normalized prompt and answer match an earlier row |
| `invalid-json` | the line is not a UTF-8 JSON object |
| `empty-row` | the line is blank, `{}`, has no prompt or answer, or the file has no rows (reported as line 0) |

Any finding makes the verdict FAIL.

## What it does not prove

- It reads only what the row declares. It cannot detect unlabelled distillation: model output with `teacher_model` and `synthetic` left out looks like any other row.
- It does not verify that a `source`, `license`, `terms` or `permission` value is true. `"source": "x"` satisfies the rule.
- It does not decide legal questions, such as whether a licence or a provider's terms allow training.
- Duplicate detection is exact matching after lowercasing and collapsing whitespace. Paraphrases are not caught.
- Traces written inline in the answer text (for example between `<think>` tags) are not recognised.

A PASS means no rule matched, nothing more.

## Install and run

Needs only Python 3 (tested on 3.12). Copy `distill_gate.py` into your repository.

```sh
python3 distill_gate.py --demo         # built-in risky demo rows, FAIL, exit 1
python3 distill_gate.py --demo-clean   # built-in clean demo rows, PASS, exit 0
python3 distill_gate.py examples/clean.jsonl
python3 distill_gate.py examples/risky.jsonl --deny-teacher demo-blocked-teacher
python3 distill_gate.py examples/risky.jsonl --json
python3 distill_gate.py examples/risky.jsonl --allow-missing-provenance
python3 -m unittest -v
```

Repeat `--deny-teacher` for each name. `--allow-missing-provenance` turns off only the `missing-provenance` rule. The demo modes also deny `demo-blocked-teacher`.

Exit status: `0` PASS, `1` FAIL, `2` usage or file error.

`--json` prints:

```json
{
  "rows": 1,
  "findings": [{"line": 1, "rule": "missing-provenance", "detail": "no source, license or terms"}],
  "counts": {"missing-provenance": 1},
  "verdict": "FAIL"
}
```

To use the explorer, open `index.html` in a browser. It makes no network requests.

## JSONL schema

One JSON object per line. Unknown fields are ignored. Field names are case-sensitive.

| Field | Type | Notes |
| --- | --- | --- |
| `prompt` / `instruction` / `messages` | string or list | `input`, if present, is also part of the duplicate check |
| `answer` / `response` / `output` | string | the first non-empty one is used |
| `source` | string | where the row came from |
| `license` / `terms` | string | what governs its use |
| `teacher_model` | string | model that generated the content |
| `synthetic` | bool | `"true"`, `"yes"` or `1` are also treated as synthetic |
| `permission` | bool or string | granted only for `true`, `"yes"`, `"granted"`, `"licensed"` |
| `reasoning`, `trace`, `reasoning_content`, `reasoning_trace`, `thinking`, `chain_of_thought` | any | checked on the row and on each message |

## CI usage

Run the gate before any training step. A non-zero exit fails the job.

```yaml
# .github/workflows/data-gate.yml
name: data-gate
on: [push, pull_request]
jobs:
  distill-gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Check training data
        run: |
          status=0
          for file in data/*.jsonl; do
            echo "== $file"
            python3 distill_gate.py "$file" --deny-teacher "your-denied-model" || status=1
          done
          exit $status
```

Each file is checked on its own, so duplicates across files are not found. To catch those, concatenate the files and check the result (every file needs a trailing newline).

## Demo data

Everything in `examples/`, the built-in demo rows and the explorer's demo buttons is hand-written placeholder data marked `DEMO`. None of it is real model output, and the model names are invented.

## Screenshots

![distill-gate explorer showing a FAIL verdict on the labelled risky demo data, with one finding per rule](screenshot-risky.png)

![distill-gate explorer showing a PASS verdict on the labelled clean demo data](screenshot-clean.png)

Both screenshots use labelled demo data, not real model outputs.
