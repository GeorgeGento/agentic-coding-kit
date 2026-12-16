"""core/ must stay harness-neutral. Run: python -m unittest tests.test_core_neutral -v

Tool names, tool-only syntax and tool config paths belong in adapters/<tool>/ or deploy.py
rendering (CLAUDE.md: "Keep core/ harness-neutral"); a stray one ships to every other tool.
"""

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CORE = REPO / "core"

FORBIDDEN = re.compile(
    r"Claude Code|\bCodex\b|\bopencode\b|SendMessage|subagent_type|isolation: \"worktree\""
    r"|~/\.claude|\.claude/|~/\.codex|\.config/opencode",
    re.IGNORECASE,
)
# Files that implement or configure a specific tool's integration, so they must name it.
ALLOWED = {
    "bin/heavy.py",  # the Claude Code hook and opencode `wrap` entry points
    "bin/worktrees.py",  # `list --quiet` is the Claude Code SessionStart hook
    "memory-seed/settings.toml",  # per-tool keys ([models.claude-code], ...)
}
TEXT_SUFFIXES = {".md", ".toml", ".py", ".js", ".json", ".txt"}


def offenders(root: Path) -> list[str]:
    """Return 'file:line: match' for every forbidden term under root outside ALLOWED."""
    found = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if not path.is_file() or path.suffix not in TEXT_SUFFIXES or rel in ALLOWED:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            match = FORBIDDEN.search(line)
            if match:
                found.append(f"{rel}:{number}: {match.group(0)}")
    return found


class CoreNeutralTests(unittest.TestCase):
    def test_core_names_no_tool(self):
        found = offenders(CORE)
        self.assertEqual(found, [], "tool-specific text in core/ (move it to adapters/<tool>/):\n"
                         + "\n".join(found))

    def test_allowlist_entries_exist(self):
        for rel in ALLOWED:
            self.assertTrue((CORE / rel).is_file(), rel)


if __name__ == "__main__":
    unittest.main()
