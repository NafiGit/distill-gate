#!/usr/bin/env python3
"""distill-gate: fail CI when training rows have unclear provenance.

Standard library only. index.html implements the same rules in JavaScript.
"""
import argparse
import hashlib
import json
import re
import sys

RULES = (
    "missing-provenance",
    "denied-teacher",
    "synthetic-without-permission",
    "trace-without-source",
    "duplicate-row",
    "invalid-json",
    "empty-row",
)
PROMPT_FIELDS = ("prompt", "instruction", "input", "messages")
ANSWER_FIELDS = ("answer", "response", "output")
TRACE_FIELDS = ("reasoning", "trace", "reasoning_content", "reasoning_trace",
                "thinking", "chain_of_thought")
PERMISSION_STRINGS = ("yes", "granted", "licensed")
# Explicit list so Python and JavaScript agree on what counts as whitespace.
SPACE = re.compile("[\t\n\v\f\r \x85\xa0\u1680\u2000-\u200a\u2028\u2029"
                   "\u202f\u205f\u3000\ufeff]+")

DEMO_DENY = ["demo-blocked-teacher"]
DEMO_CLEAN = """\
{"prompt": "[DEMO] What is 2 + 2?", "answer": "[DEMO] 4", "source": "DEMO DATA: hand-written placeholder", "license": "CC0-1.0"}
{"instruction": "[DEMO] Name a primary colour.", "output": "[DEMO] Blue", "source": "DEMO DATA: hand-written placeholder"}
{"messages": [{"role": "user", "content": "[DEMO] Say hello."}, {"role": "assistant", "content": "[DEMO] Hello."}], "terms": "DEMO DATA: internal demo terms"}
{"prompt": "[DEMO] Invent a fruit name.", "response": "[DEMO] Zorberry", "source": "DEMO DATA: placeholder synthetic row", "teacher_model": "demo-allowed-teacher", "synthetic": true, "permission": "granted", "reasoning": "[DEMO] Made-up trace."}
"""
DEMO_RISKY = """\
{"prompt": "[DEMO] Row with no origin recorded.", "answer": "[DEMO] placeholder"}
{"prompt": "[DEMO] Row from a blocked teacher.", "answer": "[DEMO] placeholder", "source": "DEMO DATA: placeholder", "teacher_model": "Demo-Blocked-Teacher-v0", "permission": true}
{"prompt": "[DEMO] Synthetic row, permission unknown.", "answer": "[DEMO] placeholder", "source": "DEMO DATA: placeholder", "synthetic": true}
{"prompt": "[DEMO] Trace with no source.", "answer": "[DEMO] placeholder", "license": "CC0-1.0", "reasoning": "[DEMO] Made-up trace."}
{"prompt": "[DEMO] Repeated row.", "answer": "[DEMO] placeholder", "source": "DEMO DATA: placeholder"}
{"prompt": "[demo]   repeated ROW.", "answer": "[DEMO] placeholder", "source": "DEMO DATA: placeholder"}
{"prompt": "[DEMO] Broken JSON line", "answer":

"""


def present(value):
    """True if a field holds something: not null, false, blank or empty."""
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(SPACE.sub("", value))
    if isinstance(value, (list, dict)):
        return bool(value)
    return True


def permitted(value):
    if value is True:
        return True
    return (isinstance(value, str)
            and SPACE.sub(" ", value).strip(" ").lower() in PERMISSION_STRINGS)


def is_synthetic(value):
    """Fail closed: "true", "yes" or 1 count as synthetic, not only true."""
    if isinstance(value, str):
        return SPACE.sub("", value).lower() not in ("", "false", "no", "0")
    return bool(value)


def strings_in(value):
    """Every string or number inside a teacher_model value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from strings_in(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings_in(item)
    elif value is not None and not isinstance(value, bool):
        yield str(value)


def normalize(value):
    if not present(value):
        return ""
    if not isinstance(value, str):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"))
    return SPACE.sub(" ", value).strip(" ").lower()


def duplicate_key(row):
    """Hash of normalized prompt+answer, or None if the row has no content."""
    prompt = [normalize(row.get(f)) for f in PROMPT_FIELDS]
    answer = next((normalize(row[f]) for f in ANSWER_FIELDS
                   if present(row.get(f))), "")
    # "prompt" and "instruction" are aliases; "input" and messages add context.
    parts = [prompt[0] or prompt[1], prompt[2], prompt[3], answer]
    if not any(parts):
        return None
    blob = json.dumps(parts, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8", "surrogatepass")).hexdigest()


def has_trace(row):
    holders = [row]
    if isinstance(row.get("messages"), list):
        holders += [m for m in row["messages"] if isinstance(m, dict)]
    return any(present(h.get(f)) for h in holders for f in TRACE_FIELDS)


def reject_constant(name):
    raise ValueError(name + " is not valid JSON")


def check_lines(lines, deny_teachers=(), allow_missing_provenance=False):
    """Check an iterable of lines (str or bytes) and return the report dict."""
    findings = []
    seen = {}
    rows = 0

    def add(line, rule, detail):
        findings.append({"line": line, "rule": rule, "detail": detail})

    for number, raw in enumerate(lines, 1):
        rows += 1
        try:
            text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            if number == 1:
                text = text.lstrip("\ufeff")
            if not SPACE.sub("", text):
                add(number, "empty-row", "blank line")
                continue
            row = json.loads(text, parse_constant=reject_constant)
            if not isinstance(row, dict):
                add(number, "invalid-json", "row is not a JSON object")
                continue
            if not row:
                add(number, "empty-row", "empty object")
                continue
            key = duplicate_key(row)
            traced = has_trace(row)
            teachers = list(strings_in(row.get("teacher_model")))
        except (ValueError, RecursionError) as exc:
            if isinstance(exc, RecursionError):
                reason = "nesting too deep"
            elif isinstance(exc, json.JSONDecodeError):
                reason = "%s at column %d" % (exc.msg, exc.colno)
            else:
                reason = str(exc)
            add(number, "invalid-json", reason)
            continue

        has_source = present(row.get("source"))
        if key is None:
            add(number, "empty-row", "no prompt or answer content")
        if not allow_missing_provenance and not (
                has_source or present(row.get("license")) or present(row.get("terms"))):
            add(number, "missing-provenance", "no source, license or terms")
        for denied in deny_teachers:
            hit = next((t for t in teachers if denied.lower() in t.lower()), None)
            if hit is not None:
                add(number, "denied-teacher", "teacher_model %s matches denied %s"
                    % (json.dumps(hit), json.dumps(denied)))
                break
        synthetic = is_synthetic(row.get("synthetic"))
        if (synthetic or present(row.get("teacher_model"))) and not permitted(row.get("permission")):
            why = "synthetic row" if synthetic else "teacher_model is set"
            add(number, "synthetic-without-permission", why + " without granted permission")
        if traced and not has_source:
            add(number, "trace-without-source", "reasoning or trace present but no source")
        if key is not None:
            if key in seen:
                add(number, "duplicate-row", "same prompt and answer as line %d" % seen[key])
            else:
                seen[key] = number

    if rows == 0:
        add(0, "empty-row", "dataset has no rows")
    counts = {}
    for rule in RULES:
        total = sum(1 for f in findings if f["rule"] == rule)
        if total:
            counts[rule] = total
    return {"rows": rows, "findings": findings, "counts": counts,
            "verdict": "FAIL" if findings else "PASS"}


def split_lines(text):
    """Split on newlines only; a final newline does not start a new row."""
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def format_report(report):
    out = ["line %d: %s: %s" % (f["line"], f["rule"], f["detail"])
           for f in report["findings"]]
    out.append("rows checked: %d" % report["rows"])
    out.append("findings: %d" % len(report["findings"]))
    out += ["  %s: %d" % item for item in report["counts"].items()]
    out.append("verdict: " + report["verdict"])
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="distill_gate.py",
        description="Fail CI when training rows have unclear provenance.",
        epilog="Exit status: 0 PASS, 1 FAIL, 2 usage or file error.")
    parser.add_argument("data", nargs="?", help="JSONL file to check")
    parser.add_argument("--deny-teacher", action="append", default=[],
                        metavar="NAME", help="deny teacher_model containing NAME "
                        "(case-insensitive, repeatable)")
    parser.add_argument("--json", action="store_true", help="print a JSON report")
    parser.add_argument("--allow-missing-provenance", action="store_true",
                        help="skip the missing-provenance rule")
    demo = parser.add_mutually_exclusive_group()
    demo.add_argument("--demo", action="store_true",
                      help="check built-in risky DEMO rows (exits 1)")
    demo.add_argument("--demo-clean", action="store_true",
                      help="check built-in clean DEMO rows (exits 0)")
    args = parser.parse_args(argv)

    is_demo = args.demo or args.demo_clean
    if is_demo == (args.data is not None):
        parser.error("give exactly one of: a data file, --demo, --demo-clean")
    if not all(SPACE.sub("", name) for name in args.deny_teacher):
        parser.error("--deny-teacher value must not be blank")

    deny = args.deny_teacher + (DEMO_DENY if is_demo else [])
    options = (deny, args.allow_missing_provenance)
    if is_demo:
        report = check_lines(split_lines(DEMO_RISKY if args.demo else DEMO_CLEAN), *options)
    else:
        try:
            with open(args.data, "rb") as handle:
                report = check_lines((l.rstrip(b"\r\n") for l in handle), *options)
        except OSError as exc:
            print("distill-gate: cannot read file: %s" % exc, file=sys.stderr)
            return 2

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        if is_demo:
            print("DEMO DATA: built-in rows, not real model outputs")
        print(format_report(report))
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
