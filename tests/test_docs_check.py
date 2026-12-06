"""Tests for core/bin/docs_check.py. Run: python -m unittest tests.test_docs_check -v

Every case builds a throwaway repo in a temp dir (plain folder unless the test needs git).
"""

import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "core" / "bin" / "docs_check.py"
spec = importlib.util.spec_from_file_location("docs_check", SCRIPT)
docs_check = importlib.util.module_from_spec(spec)
sys.modules["docs_check"] = docs_check
spec.loader.exec_module(docs_check)

BLOCK = ("**What:** w\n**Why:** y\n**How:** h\n**Use:** `provideX()`\n**Built with:** Angular\n")


class DocsCheckCase(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="aw-docs-check-test-"))
        self.addCleanup(shutil.rmtree, self.repo, True)

    def write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def problems(self, *excludes):
        return sorted((k, f) for k, f, _ in docs_check.find_problems(self.repo, list(excludes)))

    def run_main(self, *args):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = docs_check.main([str(self.repo), *args])
        return code, out.getvalue()

    def git(self, *cmd, cwd=None):
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t.test", "-c", "commit.gpgsign=false"]
        subprocess.run(git + list(cmd), cwd=cwd or self.repo, check=True, capture_output=True)

    def commit_all(self, message="c"):
        for cmd in (["add", "-A"], ["commit", "-qm", message]):
            self.git(*cmd)

    def good_tree(self):
        self.write("README.md", "# Repo\n\n| Package | What |\n| --- | --- |\n| [a](packages/a/README.md) | w |\n")
        self.write("packages/a/README.md", "# a\n\n" + BLOCK + "\n[feature](src/f/README.md)\n")
        self.write("packages/a/src/f/README.md", "# f\n\n" + BLOCK)
        self.write("packages/a/src/index.ts", "export function provideX() {}\n")


class FindProblemsTests(DocsCheckCase):
    def test_clean_tree_has_no_problems(self):
        self.good_tree()
        self.assertEqual(self.problems(), [])

    def test_broken_link_is_reported_but_code_and_web_links_are_not(self):
        self.good_tree()
        self.write("README.md", "# Repo\n[a](packages/a/README.md) [gone](nope.md) [web](https://x.test)\n"
                                "`[code](no.md)`\n```\n[fenced](no.md)\n```\n")
        self.assertEqual(self.problems(), [("link", "README.md")])

    def test_unlinked_readme_is_an_orphan(self):
        self.good_tree()
        self.write("packages/b/README.md", "# b\n\n" + BLOCK)
        self.assertEqual(self.problems(), [("orphan", "packages/b/README.md")])

    def test_readme_reached_through_an_index_page_is_not_an_orphan(self):
        self.good_tree()
        self.write("README.md", "# Repo\n[a](packages/a/README.md) [docs](docs/index.md)\n")
        self.write("docs/index.md", "[b](../packages/b/README.md)\n")
        self.write("packages/b/README.md", "# b\n\n" + BLOCK)
        self.assertEqual(self.problems(), [])

    def test_missing_labels_are_reported_but_root_needs_no_block(self):
        self.good_tree()
        self.write("packages/a/src/f/README.md", "# f\n\n**What:** w\n- **Why:** y\n**How:** h\n")
        found = docs_check.find_problems(self.repo, [])
        self.assertEqual([(k, f) for k, f, _ in found], [("block", "packages/a/src/f/README.md")])
        self.assertIn("Use, Built with", found[0][2])

    def test_block_below_the_window_does_not_count(self):
        self.good_tree()
        self.write("packages/a/src/f/README.md", "# f\n" + "\n" * docs_check.BLOCK_WINDOW + BLOCK)
        self.assertEqual(self.problems(), [("block", "packages/a/src/f/README.md")])

    def test_missing_root_readme(self):
        self.write("packages/a/README.md", "# a\n\n" + BLOCK)
        self.assertIn(("orphan", "README.md"), self.problems())

    def test_skip_dirs_and_excludes(self):
        self.good_tree()
        self.write("node_modules/x/README.md", "# x\n")
        self.write("tests/fixtures/README.md", "# fixture\n")
        self.write("vendor/y/README.md", "# y\n")
        self.write("third/z/README.md", "# z\n")
        self.assertEqual(self.problems("vendor", ".\\third\\"), [])

    def test_encoded_angled_scheme_and_protocol_relative_links(self):
        self.good_tree()
        self.write("sp ace/x.md", "x\n")
        self.write("README.md", "# Repo\n[a](packages/a/README.md) [s](sp%20ace/x.md) [t](<sp ace/x.md>)\n"
                                "[tel](tel:+30123) [unc](//127.0.0.1/x) [bad](<no such.md>)\n")
        found = docs_check.find_problems(self.repo, [])
        self.assertEqual([(k, f) for k, f, _ in found], [("link", "README.md")])
        self.assertIn("no such.md", found[0][2])

    def test_link_to_a_folder_reaches_its_readme(self):
        self.good_tree()
        self.write("README.md", "# Repo\n[a](packages/a/README.md) [b](packages/b/)\n")
        self.write("packages/b/README.md", "# b\n\n" + BLOCK)
        self.assertEqual(self.problems(), [])

    @unittest.skipUnless(shutil.which("git"), "git not on PATH")
    def test_non_ascii_path_is_checked_in_a_git_repo(self):
        self.good_tree()
        self.write("README.md", "# Repo\n[a](packages/a/README.md) [d](dé/README.md)\n")
        self.write("dé/README.md", "# d\n\n" + BLOCK + "[x](nope.md)\n")
        self.git("init", "-q")
        self.assertEqual(self.problems(), [("link", "dé/README.md")])


class UseNameTests(DocsCheckCase):
    def use_block(self, use):
        return BLOCK.replace("**Use:** `provideX()`", "**Use:** " + use)

    def test_names_are_taken_from_code_spans_only(self):
        self.write("f/README.md", self.use_block(
            "call `provideX({ mode })` or `Store.select()`, then `injectY<T>`; run `npm i pkg` and `docs`"))
        self.assertEqual(docs_check.use_names(self.repo / "f/README.md"), ["Store", "docs", "injectY", "provideX"])

    def test_renamed_entry_point_is_reported_and_markdown_mentions_do_not_count(self):
        self.good_tree()
        self.write("packages/a/src/f/README.md", "# f\n\n" + self.use_block("`provideOld()`"))
        self.write("docs/notes.md", "provideOld is mentioned here only\n")
        found = docs_check.find_problems(self.repo, [])
        self.assertEqual([(k, f) for k, f, _ in found], [("use", "packages/a/src/f/README.md")])
        self.assertIn("provideOld", found[0][2])

    def test_vendored_excluded_and_doc_copies_do_not_count(self):
        self.good_tree()
        self.write("packages/a/src/f/README.md", "# f\n\n" + self.use_block("`provideOld()`"))
        self.write("node_modules/x/i.js", "export function provideOld() {}\n")
        self.write("vendor/y/i.js", "export function provideOld() {}\n")
        self.write("notes.txt", "provideOld\n")
        self.assertEqual(self.problems("vendor"), [("use", "packages/a/src/f/README.md")])

    @unittest.skipUnless(shutil.which("git"), "git not on PATH")
    def test_git_grep_fallback_without_rg(self):
        self.good_tree()
        self.write("packages/a/src/f/README.md", "# f\n\n" + self.use_block("`provideOld()`"))
        with mock.patch.dict(os.environ, {docs_check.refs.ENV_NO_RG: "1"}):
            self.assertEqual(self.problems(), [("use", "packages/a/src/f/README.md")])
            self.write("packages/a/src/f/README.md", "# f\n\n" + BLOCK)
            self.assertEqual(self.problems(), [])

    def test_dash_or_command_use_line_needs_no_code(self):
        self.good_tree()
        self.write("packages/a/src/f/README.md", "# f\n\n" + self.use_block("— (an app; run `npm start`)"))
        self.assertEqual(self.problems(), [])


class BaselineTests(DocsCheckCase):
    def test_init_records_offenders_and_gate_then_passes(self):
        self.good_tree()
        self.write("packages/b/README.md", "# b\n")
        self.assertEqual(self.run_main()[0], 1)
        self.assertEqual(self.run_main("--baseline-init")[0], 0)
        baseline = (self.repo / docs_check.BASELINE_NAME).read_text(encoding="utf-8")
        self.assertEqual(baseline, "block packages/b/README.md\norphan packages/b/README.md\n")
        code, out = self.run_main()
        self.assertEqual(code, 0, out)
        self.assertIn("2 baselined", out)

    def test_init_refuses_to_overwrite(self):
        self.good_tree()
        self.run_main("--baseline-init")
        self.assertEqual(self.run_main("--baseline-init")[0], 2)

    def test_new_problem_fails_despite_baseline(self):
        self.good_tree()
        self.run_main("--baseline-init")
        self.write("packages/c/README.md", "# c\n")
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("packages/c/README.md: [orphan]", out)

    def test_fixed_entry_fails_until_pruned_and_prune_never_adds(self):
        self.good_tree()
        self.write("packages/b/README.md", "# b\n")
        self.run_main("--baseline-init")
        self.write("README.md", "# Repo\n[a](packages/a/README.md) [b](packages/b/README.md)\n")
        self.write("packages/d/README.md", "# d\n")
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("[orphan] fixed; run --baseline-prune", out)
        self.run_main("--baseline-prune")
        baseline = (self.repo / docs_check.BASELINE_NAME).read_text(encoding="utf-8")
        self.assertEqual(baseline, "block packages/b/README.md\n")

    def test_prune_without_baseline_creates_nothing(self):
        self.good_tree()
        self.assertEqual(self.run_main("--baseline-prune")[0], 0)
        self.assertFalse((self.repo / docs_check.BASELINE_NAME).exists())

    def baselined_b(self, root=""):
        self.write(f"{root}README.md", "# Repo\n[a](packages/a/README.md) [b](packages/b/README.md)\n")
        self.write(f"{root}packages/a/README.md", "# a\n\n" + BLOCK)
        self.write(f"{root}packages/a/index.ts", "export const provideX = 1;\n")
        self.write(f"{root}packages/b/README.md", "# b\n")

    @unittest.skipUnless(shutil.which("git"), "git not on PATH")
    def test_baselined_readme_modified_in_working_tree_must_pass(self):
        self.baselined_b()
        self.run_main("--baseline-init")
        self.git("init", "-q")
        self.commit_all()
        self.assertEqual(self.run_main()[0], 0)
        self.write("packages/b/README.md", "# b\n\nedited\n")
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("packages/b/README.md: [block]", out)

    @unittest.skipUnless(shutil.which("git"), "git not on PATH")
    def test_modified_detection_works_when_repo_is_a_subfolder_of_git(self):
        self.baselined_b("mono/")
        sub = self.repo / "mono"
        self.git("init", "-q")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(docs_check.main([str(sub), "--baseline-init"]), 0)
        self.commit_all()
        self.write("mono/packages/b/README.md", "# b\n\nedited\n")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(docs_check.main([str(sub)]), 1)

    @unittest.skipUnless(shutil.which("git"), "git not on PATH")
    def test_base_enforces_committed_edits_and_rejects_unknown_ref(self):
        self.baselined_b()
        self.run_main("--baseline-init")
        self.git("init", "-q")
        self.commit_all("base")
        self.git("tag", "base")
        self.write("packages/b/README.md", "# b\n\nedited\n")
        self.commit_all("edit")
        self.assertEqual(self.run_main()[0], 0)  # clean tree: HEAD sees nothing touched
        self.assertEqual(self.run_main("--base", "base")[0], 1)
        self.assertEqual(self.run_main("--base", "no-such-ref")[0], 2)


class CliTests(DocsCheckCase):
    def test_not_a_directory_exits_2(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(docs_check.main([str(self.repo / "missing")]), 2)

    def test_script_runs_as_main(self):
        self.good_tree()
        out = subprocess.run([sys.executable, "-I", str(SCRIPT), str(self.repo)],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("docs check: ok", out.stdout)


if __name__ == "__main__":
    unittest.main()
