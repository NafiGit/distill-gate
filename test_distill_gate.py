import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import distill_gate as gate

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = {"prompt": "[DEMO] q", "answer": "[DEMO] a", "source": "DEMO DATA"}


def report(*rows, **options):
    lines = [r if isinstance(r, (str, bytes)) else json.dumps(r) for r in rows]
    return gate.check_lines(lines, **options)


def rules(*rows, **options):
    return [f["rule"] for f in report(*rows, **options)["findings"]]


def cli(*args):
    return subprocess.run([sys.executable, os.path.join(HERE, "distill_gate.py"), *args],
                          capture_output=True, text=True, cwd=HERE)


def read(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as handle:
        return handle.read()


class RuleTests(unittest.TestCase):
    def test_missing_provenance(self):
        bare = {"prompt": "p", "answer": "a"}
        self.assertEqual(rules(bare), ["missing-provenance"])
        self.assertEqual(rules(dict(bare, source="  ")), ["missing-provenance"])
        for field in ("source", "license", "terms"):
            self.assertEqual(rules(dict(bare, **{field: "DEMO"})), [])
        self.assertEqual(rules(bare, allow_missing_provenance=True), [])

    def test_denied_teacher_substring_any_case(self):
        row = dict(BASE, teacher_model="Acme-DEMO-Teacher-v2", permission=True)
        self.assertEqual(rules(row, deny_teachers=["demo-teacher"]), ["denied-teacher"])
        self.assertEqual(rules(row, deny_teachers=["other"]), [])
        listed = dict(row, teacher_model=["ok", "demo-teacher"])
        self.assertEqual(rules(listed, deny_teachers=["DEMO-TEACHER"]), ["denied-teacher"])

    def test_synthetic_without_permission(self):
        for extra in ({"synthetic": True}, {"synthetic": "true"}, {"synthetic": 1},
                      {"teacher_model": "demo"}):
            self.assertEqual(rules(dict(BASE, **extra)), ["synthetic-without-permission"], extra)
        for extra in ({"synthetic": False}, {"synthetic": "false"}, {"synthetic": 0},
                      {"teacher_model": ""}, {"teacher_model": None}):
            self.assertEqual(rules(dict(BASE, **extra)), [], extra)

    def test_permission_variants(self):
        for value in (True, "yes", "granted", "licensed", " Granted ", "YES"):
            self.assertEqual(rules(dict(BASE, synthetic=True, permission=value)), [], value)
        for value in (False, None, "", "no", "true", "pending", "not granted", 1, ["yes"]):
            self.assertEqual(rules(dict(BASE, synthetic=True, permission=value)),
                             ["synthetic-without-permission"], value)

    def test_trace_without_source(self):
        row = {"prompt": "p", "answer": "a", "license": "DEMO"}
        for field in ("reasoning", "trace", "reasoning_content"):
            self.assertEqual(rules(dict(row, **{field: "x"})), ["trace-without-source"])
            self.assertEqual(rules(dict(row, **{field: "  "})), [])
        nested = {"license": "DEMO", "messages": [{"role": "assistant", "content": "a",
                                                   "reasoning_content": "x"}]}
        self.assertEqual(rules(nested), ["trace-without-source"])
        self.assertEqual(rules(dict(BASE, reasoning="x")), [])

    def test_duplicate_uses_normalized_prompt_and_answer(self):
        first = dict(BASE, prompt="Hello  World")
        same = {"instruction": " hello world ", "output": "[demo] A", "source": "DEMO"}
        result = report(first, same)
        self.assertEqual([(f["line"], f["rule"]) for f in result["findings"]],
                         [(2, "duplicate-row")])
        self.assertIn("line 1", result["findings"][0]["detail"])

    def test_duplicate_respects_answer_input_and_messages(self):
        self.assertEqual(rules(BASE, dict(BASE, answer="different")), [])
        self.assertEqual(rules(dict(BASE, input="one"), dict(BASE, input="two")), [])
        chat = lambda text: {"source": "DEMO", "messages": [{"role": "user", "content": text}]}
        self.assertEqual(rules(chat("a"), chat("b")), [])
        self.assertEqual(rules(chat("a"), chat("a")), ["duplicate-row"])

    def test_invalid_json_never_crashes(self):
        bad = ["{oops", "[1]", "7", '{"a": NaN}', b"\xff\xfe", "[" * 100000]
        result = report(*bad)
        self.assertEqual([f["rule"] for f in result["findings"]], ["invalid-json"] * len(bad))
        self.assertEqual([f["line"] for f in result["findings"]], list(range(1, len(bad) + 1)))

    def test_odd_values_never_crash(self):
        rules('{"prompt": "\\ud800", "answer": {"b": [null]}, "source": 3, "teacher_model": {"n": 1}}',
              deny_teachers=["x"])

    def test_empty_rows(self):
        self.assertEqual(rules(BASE, "", "{}"), ["empty-row", "empty-row"])
        self.assertEqual(rules({"source": "DEMO"}), ["empty-row"])
        self.assertEqual(rules(), ["empty-row"])


class CliTests(unittest.TestCase):
    def test_demo_exit_codes(self):
        risky, clean = cli("--demo"), cli("--demo-clean")
        self.assertEqual((risky.returncode, clean.returncode), (1, 0))
        self.assertIn("verdict: FAIL", risky.stdout)
        self.assertIn("verdict: PASS", clean.stdout)
        self.assertIn("DEMO DATA", risky.stdout)

    def test_demo_triggers_every_rule(self):
        result = json.loads(cli("--demo", "--json").stdout)
        self.assertEqual(set(result["counts"]), set(gate.RULES))

    def test_json_output_and_example_files(self):
        proc = cli("examples/risky.jsonl", "--deny-teacher", "demo-blocked-teacher", "--json")
        result = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual((result["rows"], result["verdict"]), (8, "FAIL"))
        self.assertEqual(sum(result["counts"].values()), len(result["findings"]))
        self.assertEqual(set(result["findings"][0]), {"line", "rule", "detail"})
        self.assertEqual(cli("examples/clean.jsonl").returncode, 0)

    def test_repeated_and_grouped_deny_flags(self):
        for args in (["--deny-teacher", "nomatch", "--deny-teacher", "allowed"],
                     ["--deny-teacher", "allowed", "--deny-teacher", "nomatch"]):
            self.assertEqual(cli("examples/clean.jsonl", *args).returncode, 1)

    def test_usage_and_file_errors_exit_2(self):
        for args in ([], ["nope.jsonl"], ["examples"], ["--demo", "x.jsonl"],
                     ["--demo", "--demo-clean"], ["--demo", "--deny-teacher", " "]):
            self.assertEqual(cli(*args).returncode, 2, args)

    def test_crlf_bom_and_empty_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "d.jsonl")
            for data, code in ((b"\xef\xbb\xbf" + json.dumps(BASE).encode() + b"\r\n", 0), (b"", 1)):
                with open(path, "wb") as handle:
                    handle.write(data)
                self.assertEqual(cli(path).returncode, code, data)


class ExplorerTests(unittest.TestCase):
    def test_examples_match_built_in_demo(self):
        self.assertEqual(read("examples/clean.jsonl"), gate.DEMO_CLEAN)
        self.assertEqual(read("examples/risky.jsonl"), gate.DEMO_RISKY)

    def test_page_has_no_external_resources(self):
        page = read("index.html")
        self.assertIsNone(re.search(r"https?://|\bsrc=|<link|@import|fetch\(|url\(", page))

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_javascript_matches_python(self):
        script = re.search(r'<script id="rules">(.*?)</script>', read("index.html"), re.S).group(1)
        rows = [{"prompt": "p", "answer": "a"}, {"prompt": " P ", "answer": "A", "synthetic": "yes"},
                BASE, dict(BASE, synthetic=0), dict(BASE, teacher_model=["Demo-X"], permission=" LICENSED "),
                dict(BASE, reasoning=[], source=""), {"source": "d"}, {}, [1], {"__proto__": 1},
                {"messages": [{"role": "user", "content": "x", "thinking": "t"}], "terms": "d"}]
        texts = [gate.DEMO_CLEAN, gate.DEMO_RISKY, "", "\n".join(map(json.dumps, rows))]
        cases = [[t, ["demo-blocked-teacher", "demo-x"], allow] for t in texts for allow in (False, True)]
        script += ("\nconst cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
                   "console.log(JSON.stringify(cases.map(c => checkLines(splitLines(c[0]), c[1], c[2]))));")
        proc = subprocess.run(["node", "-e", script], input=json.dumps(cases),
                              capture_output=True, text=True, check=True)
        for case, js in zip(cases, json.loads(proc.stdout)):
            py = gate.check_lines(gate.split_lines(case[0]), case[1], case[2])
            for result in (py, js):  # parser error wording differs between languages
                for finding in result["findings"]:
                    if finding["rule"] == "invalid-json":
                        finding["detail"] = ""
            self.assertEqual(js, py)


if __name__ == "__main__":
    unittest.main()
