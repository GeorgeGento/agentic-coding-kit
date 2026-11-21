"""Tests for core/bin/codegraph.py. Run: python -m unittest tests.test_codegraph -v

Every test uses a throwaway git repo in a temp dir, never a real one. graphify itself is not needed: `build` is covered by
running the script on a real repo, these cover exclusion, staleness, the .gitignore check and the command line.
"""

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "core" / "bin" / "codegraph.py"
GIT_IDENTITY = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
RUN_TIMEOUT = 60


def load():
    spec = importlib.util.spec_from_file_location("codegraph", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cg = load()


@unittest.skipUnless(shutil.which("git"), "git not installed")
class CodegraphTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aw-codegraph-")
        self.root = Path(self.tmp.name)
        self.git("init", "-q")
        (self.root / "src").mkdir()
        (self.root / "src" / "a.ts").write_text("export const a = 1;\n", encoding="utf-8")
        self.git("add", ".")
        self.git(*GIT_IDENTITY, "commit", "-q", "-m", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True, timeout=RUN_TIMEOUT)

    def write_graph(self, mtime=None):
        out = self.root / cg.OUT_DIR
        out.mkdir(exist_ok=True)
        graph = out / cg.GRAPH_FILE
        graph.write_text("{}", encoding="utf-8")
        if mtime is not None:
            os.utime(graph, (mtime, mtime))
        return graph

    def test_excludes_generated_and_vendored_folders_only(self):
        self.assertTrue(cg.is_excluded(self.root / "node_modules" / "x" / "i.js", self.root))
        self.assertTrue(cg.is_excluded(self.root / "pkg" / "dist" / "i.js", self.root))
        self.assertTrue(cg.is_excluded(self.root / "graphify-out" / "g.json", self.root))
        self.assertFalse(cg.is_excluded(self.root / "src" / "dist.ts", self.root))
        self.assertFalse(cg.is_excluded(self.root / "src" / "a.ts", self.root))

    def test_extra_excludes_take_a_folder_name_or_a_repo_relative_path(self):
        gen = self.root / "src" / "generated" / "api.ts"
        self.assertFalse(cg.is_excluded(gen, self.root))
        self.assertTrue(cg.is_excluded(gen, self.root, ("generated",)))
        self.assertTrue(cg.is_excluded(gen, self.root, ("src/generated",)))
        self.assertTrue(cg.is_excluded(gen, self.root, ("src\\generated\\",)))
        self.assertFalse(cg.is_excluded(gen, self.root, ("lib/generated",)))
        self.assertFalse(cg.is_excluded(self.root / "src" / "a.ts", self.root, ("src/generated",)))

    def test_git_visible_follows_each_languages_gitignore(self):
        (self.root / ".gitignore").write_text("target/\n.gradle/\n", encoding="utf-8")
        for name in ("target/debug/build.rs", ".gradle/cache.kt", "src/main.rs", "app/src/Main.kt"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("//\n", encoding="utf-8")
        visible = cg.git_visible(self.root)
        self.assertIn((self.root / "src" / "main.rs").resolve(), visible)
        self.assertIn((self.root / "app" / "src" / "Main.kt").resolve(), visible)
        self.assertNotIn((self.root / "target" / "debug" / "build.rs").resolve(), visible)
        self.assertNotIn((self.root / ".gradle" / "cache.kt").resolve(), visible)

    def test_git_visible_is_none_outside_a_git_repo(self):
        with tempfile.TemporaryDirectory(prefix="aw-codegraph-nogit-") as plain:
            self.assertIsNone(cg.git_visible(Path(plain)))

    def test_parse_reads_the_repo_and_repeated_excludes(self):
        command, repo, extra = cg.parse(["build", str(self.root), "--exclude", "gen", "--exclude=vendor/x"])
        self.assertEqual((command, repo, extra), ("build", self.root.resolve(), ("gen", "vendor/x")))
        self.assertEqual(cg.parse(["status"])[1], Path(".").resolve())
        self.assertIsNone(cg.parse(["build", "--exclude"]))
        self.assertIsNone(cg.parse(["build", "a", "b"]))
        self.assertIsNone(cg.parse(["build", "--unknown"]))

    def test_a_path_outside_the_root_is_excluded(self):
        self.assertTrue(cg.is_excluded(Path(tempfile.gettempdir()) / "elsewhere.ts", self.root))

    def test_status_missing_without_a_graph(self):
        self.assertEqual(cg.status(self.root), "missing")

    def test_status_fresh_after_the_last_commit_and_changes(self):
        self.write_graph(mtime=time.time() + 60)
        self.assertEqual(cg.status(self.root), "fresh")

    def test_status_stale_when_older_than_the_last_commit(self):
        self.write_graph(mtime=time.time() - 3600)
        self.assertEqual(cg.status(self.root), "stale")

    def test_status_stale_when_a_file_changed_after_the_build(self):
        self.write_graph(mtime=time.time() + 60)
        changed = self.root / "src" / "a.ts"
        changed.write_text("export const a = 2;\n", encoding="utf-8")
        os.utime(changed, (time.time() + 120, time.time() + 120))
        self.assertEqual(cg.status(self.root), "stale")

    def test_status_ignores_changes_in_excluded_folders(self):
        self.write_graph(mtime=time.time() + 60)
        vendored = self.root / "node_modules" / "x.js"
        vendored.parent.mkdir()
        vendored.write_text("x", encoding="utf-8")
        os.utime(vendored, (time.time() + 120, time.time() + 120))
        self.assertEqual(cg.status(self.root), "fresh")

    def test_is_ignored_follows_gitignore(self):
        self.assertFalse(cg.is_ignored(self.root))
        (self.root / ".gitignore").write_text("graphify-out/\n", encoding="utf-8")
        self.assertTrue(cg.is_ignored(self.root))

    def test_command_line_usage_and_status_exit_codes(self):
        run = lambda *a: subprocess.run(
            [sys.executable, str(SCRIPT), *a], capture_output=True, text=True, timeout=RUN_TIMEOUT
        )
        self.assertEqual(run().returncode, 2)
        self.assertEqual(run("nope").returncode, 2)
        self.assertEqual(run("status", str(self.root / "missing-dir")).returncode, 2)
        missing = run("status", str(self.root))
        self.assertEqual((missing.returncode, missing.stdout.strip()), (1, "codegraph: missing"))
        self.write_graph(mtime=time.time() + 60)
        fresh = run("status", str(self.root))
        self.assertEqual((fresh.returncode, fresh.stdout.strip()), (0, "codegraph: fresh"))


if __name__ == "__main__":
    unittest.main()
