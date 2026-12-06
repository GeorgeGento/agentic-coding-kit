"""Every relative markdown link in core/ must resolve. Run: python -m unittest tests.test_core_links -v

The router table and the cross-links between guidelines, protocols and roles are how agents find
the on-demand files; a rename that leaves a link dangling fails silently at runtime, so it fails here.
"""

import re
import shutil
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CORE = REPO / "core"

LINK = re.compile(r"\]\(([^)\s]+)\)")
FENCE = re.compile(r"^\s*(```|~~~)")
# Inline code and HTML comments hold format examples such as `[Title](file.md)`, not links.
NOT_PROSE = re.compile(r"`[^`]*`|<!--.*?-->")
# Targets that are not files in the repo: web links, mail links, in-page anchors.
EXTERNAL = ("http://", "https://", "mailto:", "#")
# Links whose target lives outside core/ on purpose, keyed by the file that holds them.
# rules.md links README.md, which deploy places next to it from the repo root.
OUTSIDE_CORE = {("rules.md", "README.md"): REPO / "README.md"}


def broken_links(root):
    """Return 'file:line -> target' for every relative link under root that does not resolve."""
    broken = []
    for md in sorted(root.rglob("*.md")):
        in_fence = False
        for number, line in enumerate(md.read_text(encoding="utf-8").splitlines(), 1):
            if FENCE.match(line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for target in LINK.findall(NOT_PROSE.sub("", line)):
                if target.startswith(EXTERNAL):
                    continue
                path = target.split("#", 1)[0]
                rel = md.relative_to(root).as_posix()
                resolved = OUTSIDE_CORE.get((rel, path), md.parent / path)
                if not resolved.exists():
                    broken.append(f"{rel}:{number} -> {target}")
    return broken


class CoreLinksTests(unittest.TestCase):
    def test_detector_flags_only_real_broken_links(self):
        root = Path(tempfile.mkdtemp(prefix="aw-links-test-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "a.md").write_text(
            "[gone](missing.md) [self](a.md#heading) [web](https://x.test) `[code](no.md)`\n"
            "<!-- [comment](no.md) -->\n```\n[fenced](nope.md)\n```\n",
            encoding="utf-8",
        )
        self.assertEqual(broken_links(root), ["a.md:1 -> missing.md"])

    def test_every_relative_link_resolves(self):
        broken = broken_links(CORE)
        self.assertEqual(broken, [], "broken links:\n" + "\n".join(broken))


if __name__ == "__main__":
    unittest.main()
