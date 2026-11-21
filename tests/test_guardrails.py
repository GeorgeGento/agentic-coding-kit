"""Tests for core/bin/guardrails.py. Run: python -m unittest tests.test_guardrails -v

Parsers run on embedded sample outputs and detection on throwaway temp dirs; no real linter runs.
"""

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "core" / "bin" / "guardrails.py"
spec = importlib.util.spec_from_file_location("guardrails", SCRIPT)
guardrails = importlib.util.module_from_spec(spec)
sys.modules["guardrails"] = guardrails
spec.loader.exec_module(guardrails)

ESLINT_SAMPLE = json.dumps([{"filePath": "a.ts", "messages": [
    {"ruleId": "max-lines-per-function", "message": "Function 'a' has too many lines (51). Maximum allowed is 1."},
    {"ruleId": "max-lines-per-function", "message": "Arrow function has too many lines (7). Maximum allowed is 1."},
    {"ruleId": "complexity", "message": "Async function 'b' has a complexity of 12. Maximum allowed is 1."},
    {"ruleId": "no-unused-vars", "message": "x is unused"},
    {"ruleId": None, "message": "Parsing error"}]}])

RUFF_SAMPLE = json.dumps([
    {"code": "C901", "message": "`f` is too complex (14 > 1)", "filename": "a.py"},
    {"code": "PLR0915", "message": "Too many statements (63 > 1)", "filename": "a.py"},
    {"code": "E501", "message": "Line too long (120 > 88)", "filename": "a.py"}])

CLIPPY_SAMPLE = "\n".join([
    "   Compiling demo v0.1.0",
    json.dumps({"reason": "compiler-message", "message": {
        "code": {"code": "clippy::too_many_lines"}, "message": "this function has too many lines (42/1)"}}),
    json.dumps({"reason": "compiler-message", "message": {
        "code": {"code": "clippy::cognitive_complexity"},
        "message": "the function has a cognitive complexity of (9/1)"}}),
    json.dumps({"reason": "compiler-message", "message": {"code": None, "message": "unused import"}}),
    json.dumps({"reason": "build-finished", "success": True})])


class ParserTests(unittest.TestCase):
    def test_eslint_sizes_by_rule(self):
        self.assertEqual(guardrails.parse_eslint(ESLINT_SAMPLE),
                         {"function-lines": [51, 7], "complexity": [12]})

    def test_eslint_tolerates_banner_before_json(self):
        self.assertEqual(guardrails.parse_eslint("warning: something\n" + ESLINT_SAMPLE)["complexity"], [12])

    def test_ruff_sizes_by_rule(self):
        self.assertEqual(guardrails.parse_ruff(RUFF_SAMPLE), {"complexity": [14], "statements": [63]})

    def test_clippy_sizes_by_rule(self):
        self.assertEqual(guardrails.parse_clippy(CLIPPY_SAMPLE), {"function-lines": [42], "complexity": [9]})

    def test_unrecognised_output_is_none_not_a_crash(self):
        for parser in (guardrails.parse_eslint, guardrails.parse_ruff, guardrails.parse_clippy):
            self.assertIsNone(parser("not json at all"))
            self.assertIsNone(parser(""))
        self.assertIsNone(guardrails.parse_eslint('{"a": 1}'))

    def test_wrong_shape_entries_are_skipped(self):
        self.assertEqual(guardrails.parse_eslint('[1, {"messages": 5}]'), {})
        self.assertEqual(guardrails.parse_ruff('[1, {"code": "C901", "message": "odd"}]'), {})

    def test_unparseable_output_becomes_a_could_not_measure_row(self):
        rows = guardrails._wrap("python", "ruff", None, "boom", ("complexity",), lambda path: False)
        self.assertIn("could not measure", rows[0].error)


class ScopeSplitTests(unittest.TestCase):
    REPO = Path("/repo")

    def eslint_fixture(self):
        def message(rule, text):
            return {"ruleId": rule, "message": text}
        return json.dumps([
            {"filePath": str(self.REPO / "src" / "app.ts"), "messages": [
                message("max-lines-per-function", "Function 'a' has too many lines (30). Maximum allowed is 1."),
                message("complexity", "Function 'a' has a complexity of 4. Maximum allowed is 1.")]},
            {"filePath": str(self.REPO / "src" / "app.spec.ts"), "messages": [
                message("max-lines-per-function", "Arrow function has too many lines (900). Maximum allowed is 1.")]}])

    def test_eslint_entries_keep_the_file_path(self):
        entries = guardrails.eslint_entries(self.eslint_fixture())
        self.assertEqual([(Path(p).name, k, n) for p, k, n, _line in entries],
                         [("app.ts", "function-lines", 30), ("app.ts", "complexity", 4),
                          ("app.spec.ts", "function-lines", 900)])

    def test_one_spec_and_one_source_file_are_split(self):
        is_test = guardrails.test_matcher(self.REPO, guardrails.DEFAULT_TEST_GLOBS)
        scoped = guardrails.split_by_scope(guardrails.eslint_entries(self.eslint_fixture()), is_test)
        sizes = {scope: {k: [n for _p, _l, n in items] for k, items in by_key.items()}
                 for scope, by_key in scoped.items()}
        self.assertEqual(sizes["source"], {"function-lines": [30], "complexity": [4]})
        self.assertEqual(sizes["tests"], {"function-lines": [900]})

    def test_wrap_gives_each_scope_its_own_result(self):
        is_test = guardrails.test_matcher(self.REPO, guardrails.DEFAULT_TEST_GLOBS)
        rows = guardrails._wrap("typescript", "eslint", guardrails.eslint_entries(self.eslint_fixture()), "",
                                ("function-lines",), is_test)
        self.assertEqual([(r.scope, r.values) for r in rows], [("source", [30]), ("tests", [900])])

    def test_default_globs(self):
        is_test = guardrails.test_matcher(self.REPO, guardrails.DEFAULT_TEST_GLOBS)
        for path in ("a.spec.ts", "src/a.test.tsx", "src/__tests__/a.ts", "test/a.py", "crates/x/tests/it.rs",
                     "e2e/login.ts", "/repo/src/a.spec.ts"):
            self.assertTrue(is_test(path), path)
        for path in ("src/app.ts", "src/latest.ts", "src/contest/a.ts", "specs.ts"):
            self.assertFalse(is_test(path), path)

    def test_custom_globs_replace_the_defaults(self):
        is_test = guardrails.test_matcher(self.REPO, ["**/*.cy.ts"])
        self.assertTrue(is_test("a/b.cy.ts"))
        self.assertFalse(is_test("a/b.spec.ts"))

    def test_clippy_entry_uses_the_primary_span_file(self):
        line = json.dumps({"reason": "compiler-message", "message": {
            "code": {"code": "clippy::too_many_lines"}, "message": "too many lines (42/1)",
            "spans": [{"file_name": "crates/x/tests/it.rs", "is_primary": True, "line_start": 7}]}})
        self.assertEqual(guardrails.clippy_entries(line), [("crates/x/tests/it.rs", "function-lines", 42, 7)])

    def test_test_support_folders_and_files_are_tests(self):
        is_test = guardrails.test_matcher(self.REPO, guardrails.DEFAULT_TEST_GLOBS)
        for path in ("packages/llm-chat/src/testing/conversation-lease-contract.ts", "src/__mocks__/api.ts",
                     "src/mocks/handlers.ts", "src/fixtures/user.json", "src/form.spec-util.ts",
                     "src/form.test-util.ts", "src/button.stories.ts", "src/__fixtures__/api.ts",
                     "test/seed.e2e-spec.ts", "src/seed.e2e-spec.ts", "crates/a/src/tests.rs",
                     "crates/a/src/session_tests.rs", "pkg/a_test.go", "pkg/test_a.py", "pkg/a_test.py",
                     "pkg/conftest.py"):
            self.assertTrue(is_test(path), path)
        for path in ("src/testing-tools.ts", "src/mocking.ts", "src/stories.ts"):
            self.assertFalse(is_test(path), path)

    def test_measure_file_lines_splits_tests(self):
        repo = Path(tempfile.mkdtemp(prefix="aw-guardrails-test-"))
        self.addCleanup(shutil.rmtree, repo, True)
        (repo / "a.ts").write_text("1\n2\n", encoding="utf-8")
        (repo / "a.spec.ts").write_text("1\n2\n3\n4\n5\n", encoding="utf-8")
        is_test = guardrails.test_matcher(repo, guardrails.DEFAULT_TEST_GLOBS)
        rows = guardrails.measure_file_lines(repo, "typescript", is_test)
        self.assertEqual([(r.scope, r.values) for r in rows], [("source", [2]), ("tests", [5])])


class TopOffendersTests(unittest.TestCase):
    def test_sorted_descending_and_limited(self):
        repo = Path(tempfile.gettempdir()) / "aw-top-repo"
        located = [(str(repo / "a.ts"), 3, 10), (str(repo / "b.ts"), 9, 80), (str(repo / "c.ts"), 1, 40),
                   (str(repo / "d.ts"), 2, 80)]
        top = guardrails.top_offenders(located, repo, 3)
        self.assertEqual([(t["path"], t["line"], t["value"]) for t in top],
                         [("b.ts", 9, 80), ("d.ts", 2, 80), ("c.ts", 1, 40)])

    def test_none_keeps_all(self):
        located = [("a.py", i, i) for i in range(1, 30)]
        self.assertEqual(len(guardrails.top_offenders(located, None, None)), 29)
        self.assertEqual(guardrails.top_offenders(located, None, 10)[0]["value"], 29)

    def test_distribution_carries_the_top_list(self):
        dist = guardrails.distribution("complexity", [5, 20], [("a.py", 1, 5), ("b.py", 4, 20)], None, 1)
        self.assertEqual(dist["top"], [{"path": "b.py", "line": 4, "value": 20}])

    def test_eslint_and_ruff_lines_are_read(self):
        eslint = json.dumps([{"filePath": "a.ts", "messages": [
            {"ruleId": "complexity", "line": 12, "message": "Function has a complexity of 9."}]}])
        ruff = json.dumps([{"code": "C901", "message": "`f` is too complex (14 > 1)", "filename": "a.py",
                            "location": {"row": 31, "column": 5}}])
        self.assertEqual(guardrails.eslint_entries(eslint), [("a.ts", "complexity", 9, 12)])
        self.assertEqual(guardrails.ruff_entries(ruff), [("a.py", "complexity", 14, 31)])


class RustInlineTestTests(unittest.TestCase):
    SOURCE = "fn a() {}\n" * 5 + "\n#[cfg(test)]\nmod tests {\n    fn t() {}\n}\n"  # cfg(test) on line 7

    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="aw-guardrails-test-"))
        self.addCleanup(shutil.rmtree, self.repo, True)
        (self.repo / "src").mkdir()
        (self.repo / "src" / "lib.rs").write_text(self.SOURCE, encoding="utf-8")
        (self.repo / "src" / "plain.rs").write_text("fn a() {}\n" * 3, encoding="utf-8")
        self.is_test = guardrails.test_matcher(self.repo, guardrails.DEFAULT_TEST_GLOBS)

    def test_finding_at_or_after_cfg_test_is_a_test(self):
        self.assertFalse(self.is_test("src/lib.rs", 3))
        self.assertFalse(self.is_test("src/lib.rs", 6))
        self.assertTrue(self.is_test("src/lib.rs", 7))
        self.assertTrue(self.is_test("src/lib.rs", 9))
        self.assertFalse(self.is_test("src/plain.rs", 2))

    def test_file_without_a_line_is_not_split_by_cfg_test(self):
        self.assertFalse(self.is_test("src/lib.rs"))

    def test_clippy_entries_are_split_by_the_cfg_test_line(self):
        entries = [("src/lib.rs", "function-lines", 5, 2), ("src/lib.rs", "function-lines", 3, 8)]
        scoped = guardrails.split_by_scope(entries, self.is_test)
        self.assertEqual(scoped["source"]["function-lines"], [("src/lib.rs", 2, 5)])
        self.assertEqual(scoped["tests"]["function-lines"], [("src/lib.rs", 8, 3)])

    def test_file_lines_count_code_before_cfg_test_as_source(self):
        rows = {r.scope: r for r in guardrails.measure_file_lines(self.repo, "rust", self.is_test)}
        self.assertEqual(sorted(rows["source"].values), [3, 6])  # plain.rs, lib.rs lines 1-6
        self.assertEqual(rows["tests"].values, [4])  # lib.rs lines 7-10

    def test_cfg_test_line_is_read_once_per_file(self):
        cache = {}
        path = self.repo / "src" / "lib.rs"
        self.assertEqual(guardrails.cfg_test_line(path, cache), 7)
        path.write_text("nothing\n", encoding="utf-8")
        self.assertEqual(guardrails.cfg_test_line(path, cache), 7)  # cached


class MathTests(unittest.TestCase):
    def test_percentile_nearest_rank(self):
        values = list(range(1, 101))
        self.assertEqual([guardrails.percentile(values, p) for p in (50, 90, 95, 100)], [50, 90, 95, 100])
        self.assertEqual(guardrails.percentile([7], 95), 7)
        self.assertEqual(guardrails.percentile([], 95), 0)

    def test_propose_is_default_when_code_is_small(self):
        self.assertEqual(guardrails.propose("function-lines", 20), 60)

    def test_propose_follows_p95_rounded_up(self):
        self.assertEqual(guardrails.propose("function-lines", 83), 90)
        self.assertEqual(guardrails.propose("complexity", 17), 20)

    def test_propose_never_exceeds_ceiling(self):
        self.assertEqual(guardrails.propose("function-lines", 900), 150)
        self.assertEqual(guardrails.propose("complexity", 99), 30)

    def test_distribution_counts_offenders(self):
        dist = guardrails.distribution("complexity", [3, 8, 12, 16, 25, 40])
        self.assertEqual(dist["count"], 6)
        self.assertEqual(dist["max"], 40)
        self.assertEqual(dist["above"], {"10": 4, "15": 3, "20": 2, "30": 1})
        self.assertEqual(dist["proposed"], 30)
        self.assertEqual(dist["offenders_at_proposed"], 1)

    def test_empty_distribution(self):
        dist = guardrails.distribution("file-lines", [])
        self.assertEqual((dist["count"], dist["max"], dist["proposed"]), (0, 0, 400))


class DetectTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="aw-guardrails-test-"))
        self.addCleanup(shutil.rmtree, self.repo, True)

    def write(self, name, text="x = 1\n"):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_counts_files_and_lines_per_language(self):
        self.write("a.py", "a\nb\n")
        self.write("src/lib.rs", "fn main() {}\n")
        self.write("web/app.ts", "const a = 1;\n")
        self.write("web/types.d.ts", "declare const a: number;\n")
        self.write("README.md")
        stacks = guardrails.detect(self.repo)
        self.assertEqual(sorted(stacks), ["python", "rust", "typescript"])
        self.assertEqual((stacks["python"]["files"], stacks["python"]["lines"]), (1, 2))
        self.assertEqual(stacks["typescript"]["files"], 1)

    def test_skips_vendored_folders_outside_git(self):
        self.write("node_modules/dep/index.js")
        self.write("target/debug/build.rs")
        self.write("main.py")
        self.assertEqual(list(guardrails.detect(self.repo)), ["python"])

    def test_configured_flags(self):
        self.write("a.py")
        self.write("pyproject.toml", "[tool.ruff]\nline-length = 100\n")
        self.write("b.ts")
        self.write("eslint.config.mjs", "export default [];\n")
        stacks = guardrails.detect(self.repo)
        self.assertTrue(stacks["python"]["configured"])
        self.assertTrue(stacks["typescript"]["configured"])
        self.assertFalse(stacks["typescript"]["available"])  # no node_modules in the temp repo

    def test_unconfigured_python(self):
        self.write("a.py")
        self.assertFalse(guardrails.detect(self.repo)["python"]["configured"])

    def test_manual_languages_are_named(self):
        self.write("Main.kt")
        self.write("main.go")
        stacks = guardrails.detect(self.repo)
        self.assertIn("detekt", stacks["kotlin"]["linter"])
        self.assertIn("golangci-lint", stacks["go"]["linter"])

    def test_empty_repo(self):
        self.assertEqual(guardrails.detect(self.repo), {})


class BaselineTests(unittest.TestCase):
    def test_eslint_suppression_totals(self):
        repo = Path(tempfile.mkdtemp(prefix="aw-guardrails-test-"))
        self.addCleanup(shutil.rmtree, repo, True)
        (repo / "eslint-suppressions.json").write_text(json.dumps({
            "a.ts": {"complexity": {"count": 2}, "max-lines": {"count": 1}},
            "b.ts": {"complexity": {"count": 3}}}), encoding="utf-8")
        self.assertEqual(guardrails.eslint_baseline(repo), {"complexity": 5, "max-lines": 1})

    def test_missing_or_corrupt_suppressions_file(self):
        repo = Path(tempfile.mkdtemp(prefix="aw-guardrails-test-"))
        self.addCleanup(shutil.rmtree, repo, True)
        self.assertEqual(guardrails.eslint_baseline(repo), {})
        (repo / "eslint-suppressions.json").write_text("{oops", encoding="utf-8")
        self.assertEqual(guardrails.eslint_baseline(repo), {})


class CommandLineTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=60)

    def test_usage_error(self):
        self.assertEqual(self.run_cli().returncode, guardrails.EXIT_USAGE)
        self.assertEqual(self.run_cli("detect", "--bogus").returncode, guardrails.EXIT_USAGE)

    def test_detect_json_on_temp_dir(self):
        repo = Path(tempfile.mkdtemp(prefix="aw-guardrails-test-"))
        self.addCleanup(shutil.rmtree, repo, True)
        (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        result = self.run_cli("detect", str(repo), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["python"]["files"], 1)

    def test_missing_directory(self):
        self.assertEqual(self.run_cli("detect", "/no/such/dir-aw").returncode, guardrails.EXIT_USAGE)


if __name__ == "__main__":
    unittest.main()
