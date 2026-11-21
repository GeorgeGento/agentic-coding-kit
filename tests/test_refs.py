"""Tests for core/bin/refs.py. Run: python -m unittest tests.test_refs -v

Every test uses a throwaway git repo in a temp dir, never a real one.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "core" / "bin"
SCRIPT = BIN / "refs.py"
RUN_TIMEOUT = 60
sys.path.insert(0, str(BIN))
import refs  # noqa: E402

LINK_CASE = "\n".join(['[[link]]', 'name = "case"', '[[link.side]]', 'form = "snake"',
                       '[[link.side]]', 'form = "camel"', ""])
LINK_COMMAND = "\n".join(['[[link]]', 'name = "command"',
                          '[[link.side]]', 'form = "snake"', "pattern = 'fn {name}\\b'",
                          '[[link.side]]', 'form = "kebab"', "pattern = 'allow-{name}'", ""])
GOOD_CONFIG = LINK_CASE.replace('form = "camel"', 'form = "camel"\npattern = \'{name}\\b\'')


@unittest.skipUnless(shutil.which("git"), "git not installed")
class RefsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aw-refs-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.make_repo("repo")

    def make_repo(self, name, files=None):
        repo = self.tmp / name
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, timeout=RUN_TIMEOUT)
        for rel, text in (files or {}).items():
            self.write(repo, rel, text)
        return repo

    def write(self, repo, rel, text):
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def run_refs(self, *args, rg=True, cwd=None):
        env = {**os.environ}
        if not rg:
            env[refs.ENV_NO_RG] = "1"
        return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd or self.repo,
                              capture_output=True, text=True, encoding="utf-8", timeout=RUN_TIMEOUT, env=env)

    def hits(self, *args, **kwargs):
        result = self.run_refs(*args, "--json", **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def files(self, data):
        return sorted({h["file"] for h in data["hits"]})

    def test_matches_whole_words_only(self):
        self.write(self.repo, "a.ts", "const x = Runner;\nconst y = TauriRunner;\nRunner2();\n")
        self.assertEqual([h["line"] for h in self.hits("Runner")["hits"]], [1])

    def test_name_with_punctuation_is_literal(self):
        self.write(self.repo, "a.ts", "get('assistant.voicePauseMs');\nget('assistantXvoicePauseMs');\n")
        self.assertEqual([h["line"] for h in self.hits("assistant.voicePauseMs")["hits"]], [1])

    def test_honours_gitignore_and_includes_untracked(self):
        self.write(self.repo, ".gitignore", "ignored/\n")
        self.write(self.repo, "ignored/a.txt", "needle\n")
        self.write(self.repo, "new.txt", "needle\n")
        self.assertEqual(self.files(self.hits("needle")), ["new.txt"])

    def test_exclude_flag_and_config(self):
        self.write(self.repo, "vendor/a.txt", "needle\n")
        self.write(self.repo, "src/b.txt", "needle\n")
        self.write(self.repo, "gen/c.txt", "needle\n")
        self.assertEqual(self.files(self.hits("needle", "--exclude", "vendor")), ["gen/c.txt", "src/b.txt"])
        self.write(self.repo, "refs.toml", 'exclude = ["gen"]\n')
        self.assertEqual(self.files(self.hits("needle", "--exclude", "vendor")), ["src/b.txt"])

    def test_form_transforms(self):
        words = refs.split_words("endpointSilenceMs")
        self.assertEqual(words, ["endpoint", "silence", "ms"])
        self.assertEqual(refs.split_words("HTTPServer2"), ["http", "server", "2"])
        self.assertEqual(refs.split_words("endpoint-silence_ms"), ["endpoint", "silence", "ms"])
        self.assertEqual([refs.render(words, f) for f in refs.FORMS],
                         ["endpoint_silence_ms", "endpointSilenceMs", "endpoint-silence-ms", "EndpointSilenceMs"])

    def test_link_from_ts_string_to_rust_command(self):
        self.write(self.repo, "refs.toml", LINK_COMMAND)
        self.write(self.repo, "front.ts", "invoke('plugin:x|voice_unload');\n")
        self.write(self.repo, "perm.toml", 'identifier = "allow-voice-unload"\nvoice-unload = "other line"\n')
        data = self.hits("voice_unload")
        self.assertEqual(self.files(data), ["front.ts"])
        group = data["linked"][0]
        self.assertEqual((group["link"], group["form"], group["name"]), ("command", "kebab", "voice-unload"))
        self.assertEqual([h["line"] for h in group["hits"]], [1])  # only the allow- line matches the pattern

    def test_link_finds_hits_in_another_repo(self):
        self.write(self.repo, "refs.toml", LINK_CASE)
        self.write(self.repo, "a.rs", "endpoint_silence_ms: u32,\n")
        other = self.make_repo("other", {"b.ts": "endpointSilenceMs: number;\n"})
        data = self.hits("endpoint_silence_ms", "--repo", str(self.repo), "--repo", str(other))
        self.assertEqual(data["repos"], ["repo", "other"])
        self.assertEqual([h["repo"] for h in data["hits"]], ["repo"])
        self.assertEqual([(h["repo"], h["file"]) for h in data["linked"][0]["hits"]], [("other", "b.ts")])

    def test_link_from_camel_back_to_snake(self):
        self.write(self.repo, "refs.toml", LINK_CASE)
        self.write(self.repo, "a.rs", "endpoint_silence_ms: u32,\n")
        self.write(self.repo, "b.ts", "endpointSilenceMs: number;\n")
        data = self.hits("endpointSilenceMs")
        self.assertEqual(self.files(data), ["b.ts"])
        self.assertEqual(data["linked"][0]["name"], "endpoint_silence_ms")

    def test_several_repos_group_by_repo(self):
        other = self.make_repo("other", {"b.txt": "needle\n"})
        self.write(self.repo, "a.txt", "needle\n")
        data = self.hits("needle", "--repo", str(self.repo), "--repo", str(other))
        self.assertEqual([(h["repo"], h["file"]) for h in data["hits"]], [("other", "b.txt"), ("repo", "a.txt")])

    def test_json_shape_and_text_output(self):
        self.write(self.repo, "a.txt", "  needle here  \n")
        data = self.hits("needle")
        self.assertEqual(set(data), {"name", "repos", "hits", "linked"})
        self.assertEqual(data["hits"], [{"repo": "repo", "file": "a.txt", "line": 1, "text": "needle here"}])
        text = self.run_refs("needle").stdout
        self.assertIn("refs needle: 1 hits in 1 files", text)
        self.assertIn("repo/a.txt", text)
        self.assertIn("1: needle here", text)

    def test_max_limits_listed_hits(self):
        self.write(self.repo, "a.txt", "needle\n" * 5)
        text = self.run_refs("needle", "--max", "2").stdout
        self.assertIn("5 hits", text)
        self.assertIn("... 3 more", text)

    def test_check_accepts_good_and_rejects_bad_config(self):
        self.write(self.repo, "refs.toml", GOOD_CONFIG)
        self.assertEqual(self.run_refs("check").returncode, 0)
        cases = {
            "bad regex": GOOD_CONFIG.replace("'{name}\\b'", "'({name}'"),
            "no placeholder": GOOD_CONFIG.replace("'{name}\\b'", "'plain'"),
            "bad form": GOOD_CONFIG.replace('"camel"', '"title"'),
            "one side": '[[link]]\nname = "g"\n[[link.side]]\nform = "snake"\n',
            "bad toml": "exclude = [",
        }
        for label, text in cases.items():
            with self.subTest(label):
                self.write(self.repo, "refs.toml", text)
                result = self.run_refs("check")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("FAIL", result.stdout)

    def test_example_config_is_valid(self):
        self.assertEqual(refs.validate_config(refs.tomllib.loads(
            (BIN / "refs.example.toml").read_text(encoding="utf-8"))), [])

    def test_git_grep_fallback_matches_default_search(self):
        self.write(self.repo, ".gitignore", "ignored/\n")
        self.write(self.repo, "ignored/a.txt", "needle\n")
        self.write(self.repo, "a.txt", "needle\nneedles\n")
        self.assertEqual(self.hits("needle", rg=False)["hits"], self.hits("needle")["hits"])
        self.assertEqual(self.files(self.hits("needle", rg=False)), ["a.txt"])

    def test_works_outside_git(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        self.write(plain, "a.txt", "needle\n")
        self.assertEqual(self.files(self.hits("needle", "--repo", str(plain), rg=False, cwd=plain)), ["a.txt"])


if __name__ == "__main__":
    unittest.main()
