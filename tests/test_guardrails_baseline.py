"""Tests for the Rust baseline part of core/bin/guardrails.py (baseline-rust, report counts, test modules).

Run: python -m unittest tests.test_guardrails_baseline -v. Temp dirs only; clippy is never run.
"""

import importlib.util
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "core" / "bin" / "guardrails.py"
spec = importlib.util.spec_from_file_location("guardrails_baseline_under_test", SCRIPT)
guardrails = importlib.util.module_from_spec(spec)
sys.modules["guardrails_baseline_under_test"] = guardrails
spec.loader.exec_module(guardrails)

TOO_LONG = "clippy::too_many_lines"
COGNITIVE = "clippy::cognitive_complexity"
DATE = "2026-11-22"


class CfgTestModTests(unittest.TestCase):
    def mods(self, source: str) -> list[int]:
        return guardrails.cfg_test_mod_lines(source.splitlines())

    def test_only_inline_modules_count(self):
        source = ("#[cfg(test)]\nfn helper() {}\n"           # a fn: not a module
                  "#[cfg(test)]\nmod tests;\n"                 # a declaration: its code is in another file
                  "#[cfg(test)]\nmod inline {\n}\n"
                  "#[cfg(all(test, feature = \"x\"))]\nmod gated {\n}\n")
        self.assertEqual(self.mods(source), [5, 8])

    def test_attributes_between_and_across_lines(self):
        source = "#[cfg(test)]\n#[allow(\n    clippy::too_many_lines,\n    reason = \"x\"\n)]\nmod tests {\n}\n"
        self.assertEqual(self.mods(source), [1])

    def test_first_module_starts_the_test_region(self):
        repo = Path(tempfile.mkdtemp(prefix="aw-guardrails-test-"))
        self.addCleanup(shutil.rmtree, repo, True)
        path = repo / "a.rs"
        path.write_text("#[cfg(test)]\nfn f() {}\nfn src() {}\n#[cfg(test)]\nmod tests {\n}\n", encoding="utf-8")
        self.assertEqual(guardrails.cfg_test_line(path, {}), 4)  # the fn on line 2 does not start it


class AllowAttrTests(unittest.TestCase):
    def test_short_attribute_stays_on_one_line(self):
        self.assertEqual(guardrails._allow_attr({TOO_LONG}, f"guardrails baseline {DATE}", "    ", kind="expect"),
                         f'    #[expect({TOO_LONG}, reason = "guardrails baseline {DATE}")]')

    def test_long_arguments_wrap_the_way_rustfmt_does(self):
        text = guardrails._allow_attr({TOO_LONG, COGNITIVE}, "guardrails tests", "")
        self.assertEqual(text, f'#[allow(\n    {TOO_LONG},\n    {COGNITIVE},\n    reason = "guardrails tests"\n)]')

    def test_inner_attribute(self):
        self.assertTrue(guardrails._allow_attr({TOO_LONG}, "r", inner=True).startswith("#!["))

    def test_only_the_lints_given_are_named(self):
        self.assertNotIn("cognitive", guardrails._allow_attr({TOO_LONG}, "r", kind="expect"))

    def test_expect_on_modern_toolchains_allow_otherwise(self):
        original = guardrails._run
        self.addCleanup(setattr, guardrails, "_run", original)
        for version, kind in (("rustc 1.91.0 (abc 2026-01-01)", "expect"), ("rustc 1.80.1 (abc)", "allow"),
                              ("", "allow")):
            guardrails._run = lambda cmd, cwd, env_extra=None, v=version: (v, "")
            self.assertEqual(guardrails.baseline_attr_kind(Path(".")), kind)


class PlanAndApplyTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="aw-guardrails-test-"))
        self.addCleanup(shutil.rmtree, self.repo, True)
        (self.repo / "src").mkdir()
        (self.repo / "tests").mkdir()
        self.is_test = guardrails.test_matcher(self.repo, guardrails.DEFAULT_TEST_GLOBS)

    def write(self, name: str, text: str, newline: str = "\n") -> Path:
        path = self.repo / name
        path.write_bytes(text.replace("\n", newline).encode("utf-8"))
        return path

    def plan(self, findings, kind="expect"):
        return guardrails.plan_rust_allows(self.repo, findings, self.is_test, DATE, kind)

    def test_source_function_gets_an_expect_with_its_indent_and_only_its_lints(self):
        self.write("src/lib.rs", "struct S;\nimpl S {\n    pub fn long() {}\n}\n")
        plan = self.plan([("src/lib.rs", 3, TOO_LONG)])
        guardrails.apply_rust_allows(self.repo, plan["edits"])
        self.assertEqual((self.repo / "src" / "lib.rs").read_text(encoding="utf-8").splitlines()[2:4],
                         [f'    #[expect({TOO_LONG}, reason = "guardrails baseline {DATE}")]', "    pub fn long() {}"])

    def test_both_lints_on_one_function_share_one_attribute(self):
        self.write("src/lib.rs", "fn long() {}\n")
        plan = self.plan([("src/lib.rs", 1, TOO_LONG), ("src/lib.rs", 1, COGNITIVE)])
        self.assertEqual(len(plan["edits"]["src/lib.rs"]), 1)
        self.assertIn(COGNITIVE, plan["edits"]["src/lib.rs"][0][1])

    def test_crlf_files_keep_their_line_endings(self):
        path = self.write("src/lib.rs", "fn a() {}\nfn long() {}\n", newline="\r\n")
        guardrails.apply_rust_allows(self.repo, self.plan([("src/lib.rs", 2, TOO_LONG)])["edits"])
        data = path.read_bytes()
        self.assertEqual(data.count(b"\r\n"), data.count(b"\n"))
        self.assertEqual(data.count(b"\n"), 3)

    def test_finding_in_an_inline_test_module_gets_one_allow_on_that_module(self):
        self.write("src/lib.rs", "#[cfg(test)]\nfn helper() {}\nfn src() {}\n#[cfg(test)]\nmod one {\n    fn t() {}\n}\n"
                                 "#[cfg(test)]\nmod two {\n    fn t() {}\n}\n")
        plan = self.plan([("src/lib.rs", 10, TOO_LONG), ("src/lib.rs", 10, COGNITIVE)])
        self.assertEqual([index for index, _text in plan["edits"]["src/lib.rs"]], [8])  # under the second cfg(test)
        text = plan["edits"]["src/lib.rs"][0][1]
        self.assertTrue(text.startswith("#[allow("))
        self.assertIn("guardrails tests", text)

    def test_test_file_gets_an_inner_allow_after_a_multi_line_header_attribute(self):
        self.write("tests/it.rs", '//! Doc.\n#![cfg(all(\n    feature = "a",\n    feature = "b"\n))]\n\nmod support;\n')
        guardrails.apply_rust_allows(self.repo, self.plan([("tests/it.rs", 7, TOO_LONG)])["edits"])
        lines = (self.repo / "tests" / "it.rs").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[4], "))]")
        self.assertTrue(lines[5].startswith("#![allow("))
        self.assertEqual(lines[-1], "mod support;")
        self.assertIn("", lines)  # the blank line before the first item survives

    def test_test_file_without_a_header_gets_a_separating_blank_line(self):
        self.write("tests/it.rs", "mod support;\n")
        guardrails.apply_rust_allows(self.repo, self.plan([("tests/it.rs", 1, TOO_LONG)])["edits"])
        lines = (self.repo / "tests" / "it.rs").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[-2:], ["", "mod support;"])

    def test_generated_files_are_listed_not_edited(self):
        self.write("src/gen.rs", "// @generated by tool\nfn long() {}\n")
        plan = self.plan([("src/gen.rs", 2, TOO_LONG)])
        self.assertEqual(plan["edits"], {})
        self.assertEqual(len(plan["generated"]), 1)

    def test_paths_with_dotdot_resolve_and_outside_paths_are_skipped(self):
        self.write("src/lib.rs", "fn long() {}\n")
        plan = self.plan([("tests/../src/lib.rs", 1, TOO_LONG), ("../elsewhere.rs", 1, TOO_LONG),
                          ("src/missing.rs", 1, TOO_LONG)])
        self.assertEqual(list(plan["edits"]), ["src/lib.rs"])

    def test_clippy_lint_findings_read_any_size(self):
        line = ('{"reason":"compiler-message","message":{"code":{"code":"clippy::too_many_lines"},'
                '"message":"this function has too many lines (61/60)",'
                '"spans":[{"file_name":"src/lib.rs","line_start":4,"is_primary":true}]}}')
        self.assertEqual(guardrails.clippy_lint_findings(line + "\nnot json\n"), [("src/lib.rs", 4, TOO_LONG)])


class ReportCountTests(unittest.TestCase):
    def test_expect_allow_and_test_module_attributes_are_counted_apart(self):
        repo = Path(tempfile.mkdtemp(prefix="aw-guardrails-test-"))
        self.addCleanup(shutil.rmtree, repo, True)
        (repo / "a.rs").write_text(
            f'#[expect({TOO_LONG}, reason = "guardrails baseline {DATE}")]\nfn a() {{}}\n'
            f'#[allow({TOO_LONG}, reason = "guardrails baseline {DATE}")]\nfn b() {{}}\n'
            f'#[allow(\n    {TOO_LONG},\n    {COGNITIVE},\n    reason = "guardrails tests"\n)]\nmod tests {{}}\n'
            '#[allow(clippy::expect_used)]\nfn c() {}\n', encoding="utf-8")
        original = guardrails.shutil.which
        self.addCleanup(setattr, guardrails.shutil, "which", original)
        guardrails.shutil.which = lambda name: None  # no cargo: only the attribute counts are read
        entry = guardrails._report_rust(repo)
        self.assertEqual(entry["baseline"], {f"baseline allow/expect {TOO_LONG}": 2,
                                             f"allow on test modules {TOO_LONG}": 1,
                                             f"allow on test modules {COGNITIVE}": 1})


if __name__ == "__main__":
    unittest.main()
