"""Tests for adapters/claude-code/skills/setup/install_skills.py. Run: python -m unittest tests.test_install_skills -v

git is stubbed and overlays run on throwaway temp dirs; no network.
"""

import importlib.util
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SETUP = Path(__file__).resolve().parent.parent / "adapters" / "claude-code" / "skills" / "setup"
spec = importlib.util.spec_from_file_location("install_skills", SETUP / "install_skills.py")
install_skills = importlib.util.module_from_spec(spec)
sys.modules["install_skills"] = install_skills
spec.loader.exec_module(install_skills)


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="egf-install-skills-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class OverlayTests(TempDirCase):
    def test_overlay_replaces_skill_and_keeps_upstream(self):
        overlays = self.tmp / "overlays"
        overlays.mkdir()
        (overlays / "demo.md").write_text("ours", encoding="utf-8")
        dest = self.tmp / "demo"
        dest.mkdir()
        (dest / "SKILL.md").write_text("upstream", encoding="utf-8")

        self.assertTrue(install_skills._apply_overlay("demo", dest, overlays))
        self.assertEqual((dest / "SKILL.md").read_text(encoding="utf-8"), "ours")
        self.assertEqual((dest / "UPSTREAM-SKILL.md").read_text(encoding="utf-8"), "upstream")

    def test_no_overlay_leaves_skill_alone(self):
        dest = self.tmp / "demo"
        dest.mkdir()
        (dest / "SKILL.md").write_text("upstream", encoding="utf-8")

        self.assertFalse(install_skills._apply_overlay("demo", dest, self.tmp / "missing"))
        self.assertEqual((dest / "SKILL.md").read_text(encoding="utf-8"), "upstream")
        self.assertFalse((dest / "UPSTREAM-SKILL.md").exists())


class CheckoutTests(TempDirCase):
    def _calls(self, ref):
        with mock.patch.object(install_skills, "_git") as git:
            install_skills._checkout("https://example.invalid/r", ref, "skills/x", self.tmp)
        return [c.args[0] for c in git.call_args_list]

    def test_pinned_ref_fetches_that_commit(self):
        sha = "a" * 40
        calls = self._calls(sha)
        self.assertNotIn("clone", [c[0] for c in calls])
        self.assertIn(["-C", str(self.tmp), "fetch", "--depth", "1", "--filter=blob:none", "origin", sha], calls)
        self.assertEqual(calls[-1], ["-C", str(self.tmp), "checkout", "-q", "FETCH_HEAD"])

    def test_no_ref_clones_branch_tip(self):
        calls = self._calls(None)
        self.assertEqual(calls[0][0], "clone")
        self.assertEqual(calls[1], ["-C", str(self.tmp), "sparse-checkout", "set", "skills/x"])


class CatalogTests(unittest.TestCase):
    def test_refs_are_full_shas(self):
        for name, meta in install_skills.CATALOG.items():
            if "ref" in meta:
                self.assertRegex(meta["ref"], r"^[0-9a-f]{40}$", name)

    def test_every_overlay_has_a_catalog_entry(self):
        for overlay in (SETUP / "overlays").glob("*.md"):
            self.assertIn(overlay.stem, install_skills.CATALOG, overlay.name)

    def test_modern_web_overlay_is_offline(self):
        text = (SETUP / "overlays" / "modern-web-guidance.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nname: modern-web-guidance\n"))
        # Mentions of npx are only the "never run it" cross-link note, never a command to run.
        self.assertIsNone(re.search(r"^\s*(npx|pnpx)\s", text, re.MULTILINE))
        # The trigger must not force itself onto every frontend task (upstream says "MANDATORY: Execute FIRST").
        frontmatter = text.split("\n---\n", 1)[0]
        self.assertNotIn("MANDATORY", frontmatter)


if __name__ == "__main__":
    unittest.main()
