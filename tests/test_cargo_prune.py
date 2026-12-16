"""Tests for core/bin/cargo_prune.py. Run: python -m unittest tests.test_cargo_prune -v"""

import io
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

BIN = Path(__file__).resolve().parent.parent / "core" / "bin"
sys.path.insert(0, str(BIN))
import cargo_prune  # noqa: E402
import heavy  # noqa: E402

DAY = cargo_prune.DAY_SECONDS
NOW = 1_800_000_000.0
HASH_A = "0123456789abcdef"
HASH_B = "fedcba9876543210"


def write(path: Path, size: int, age_days: float, now: float = NOW) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    stamp = now - age_days * DAY
    os.utime(path, (stamp, stamp))
    return path


def unit(kind: str, age_days: float, size: int) -> cargo_prune.Unit:
    return cargo_prune.Unit(kind, f"{kind}-{age_days}-{size}", [], NOW - age_days * DAY, size)


class PlanTests(unittest.TestCase):
    def test_each_kind_has_its_own_age_limit(self):
        units = [unit("incremental", 8, 1), unit("incremental", 6, 1), unit("artifact", 8, 1), unit("artifact", 31, 1)]
        doomed = cargo_prune.plan(units, NOW, 7, 30, 0)
        self.assertEqual([(u.kind, round((NOW - u.mtime) / DAY)) for u in doomed], [("incremental", 8), ("artifact", 31)])

    def test_the_cap_takes_the_oldest_first_until_it_fits(self):
        units = [unit("artifact", 1, 40), unit("artifact", 5, 40), unit("artifact", 3, 40)]
        doomed = cargo_prune.plan(units, NOW, 7, 30, 80)
        self.assertEqual([round((NOW - u.mtime) / DAY) for u in doomed], [5])
        self.assertEqual(len(cargo_prune.plan(units, NOW, 7, 30, 30)), 3)
        self.assertEqual(cargo_prune.plan(units, NOW, 7, 30, 0), [])


class TreeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.target = Path(self.tmp.name) / "target"
        debug = self.target / "debug"
        # An old crate (deps files + fingerprint + build script output share its hash), a fresh crate, an old and a
        # fresh incremental cache, and a cross-target profile.
        write(debug / "deps" / f"libold-{HASH_A}.rlib", 1000, 40)
        write(debug / "deps" / f"old-{HASH_A}.d", 10, 40)
        write(debug / ".fingerprint" / f"old-{HASH_A}" / "lib-old", 5, 40)
        write(debug / "build" / f"old-{HASH_A}" / "out" / "gen.rs", 50, 40)
        write(debug / "deps" / f"libfresh-{HASH_B}.rlib", 2000, 1)
        write(debug / "incremental" / "old-1a2b" / "s-1" / "query-cache.bin", 300, 10)
        write(debug / "incremental" / "fresh-3c4d" / "s-2" / "query-cache.bin", 400, 2)
        write(self.target / "x86_64-unknown-linux-gnu" / "debug" / "deps" / f"libold-{HASH_A}.rlib", 70, 90)
        (debug / "doc").mkdir()
        # A folder's own mtime counts towards its unit's age and is the real clock here: back-date every folder, so
        # only the file ages set above decide (the tests must not depend on today's date).
        ancient = NOW - 365 * DAY
        for root, _dirs, _files in os.walk(self.target):
            os.utime(root, (ancient, ancient))
        self.settings = cargo_prune.Settings(targets=[self.target], max_gb=0)

    def tearDown(self):
        self.tmp.cleanup()

    def test_profiles_are_found_at_both_levels(self):
        names = [p.relative_to(self.target).as_posix() for p in cargo_prune.profiles_of(self.target)]
        self.assertEqual(names, ["debug", "x86_64-unknown-linux-gnu/debug"])

    def test_a_crate_is_one_unit_across_deps_fingerprint_and_build(self):
        units = cargo_prune.scan_profile(self.target / "debug")
        old = next(u for u in units if u.key == HASH_A)
        self.assertEqual(len(old.paths), 4)
        self.assertEqual(old.size, 1065)
        self.assertEqual(sorted(u.key for u in units if u.kind == "incremental"),
                         ["incremental/fresh-3c4d", "incremental/old-1a2b"])

    def test_a_dry_run_reports_and_deletes_nothing(self):
        report = cargo_prune.prune_target(self.target, self.settings, NOW, dry_run=True)
        self.assertEqual(report.units, 3)
        self.assertEqual(report.freed, 1065 + 300 + 70)
        self.assertTrue((self.target / "debug" / "deps" / f"libold-{HASH_A}.rlib").exists())

    def test_old_output_goes_and_fresh_output_stays(self):
        report = cargo_prune.prune_target(self.target, self.settings, NOW, dry_run=False)
        debug = self.target / "debug"
        self.assertEqual(report.by_kind, {"artifact": [2, 1135], "incremental": [1, 300]})
        self.assertFalse((debug / "deps" / f"libold-{HASH_A}.rlib").exists())
        self.assertFalse((debug / ".fingerprint" / f"old-{HASH_A}").exists())
        self.assertFalse((debug / "build" / f"old-{HASH_A}").exists())
        self.assertFalse((debug / "incremental" / "old-1a2b").exists())
        self.assertTrue((debug / "deps" / f"libfresh-{HASH_B}.rlib").exists())
        self.assertTrue((debug / "incremental" / "fresh-3c4d").exists())
        self.assertTrue((debug / "doc").exists())

    def test_the_age_limits_are_parameters(self):
        settings = cargo_prune.Settings(targets=[self.target], incremental_days=1, artifact_days=100, max_gb=0)
        report = cargo_prune.prune_target(self.target, settings, NOW, dry_run=True)
        self.assertEqual(report.by_kind, {"incremental": [2, 700]})

    def test_a_profile_with_a_running_build_is_skipped(self):
        held = cargo_prune._try_lock(self.target / "debug" / cargo_prune.CARGO_LOCK)
        self.assertIsNotNone(held)
        try:
            report = cargo_prune.prune_target(self.target, self.settings, NOW, dry_run=False)
        finally:
            cargo_prune._unlock(held)
        self.assertEqual([p.name for p in report.skipped], ["debug"])
        self.assertTrue((self.target / "debug" / "deps" / f"libold-{HASH_A}.rlib").exists())
        # The other profile was pruned.
        self.assertFalse((self.target / "x86_64-unknown-linux-gnu" / "debug" / "deps" / f"libold-{HASH_A}.rlib").exists())

    def test_the_cli_prints_one_line_per_target(self):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(cargo_prune.time, "time", return_value=NOW):
            code = cargo_prune.main(["--target", str(self.target), "--max-gb", "0", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("would free", out.getvalue())
        self.assertIn("artifact 2 units", out.getvalue())


class AutoAndSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {
            "AW_HEAVY_DIR": str(self.root / "heavy"),
            "AW_SETTINGS": str(self.root / "settings.toml"),
        })
        self.env.start()
        os.environ.pop("CARGO_TARGET_DIR", None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_the_automatic_run_is_due_once_a_day(self):
        self.assertTrue(cargo_prune.due(NOW))
        self.assertFalse(cargo_prune.due(NOW + 60))
        self.assertTrue(cargo_prune.due(NOW + DAY + 1))

    def test_settings_and_the_shared_target_are_read(self):
        (self.root / "settings.toml").write_text(
            'cargo_prune_targets = ["/extra"]\ncargo_prune_incremental_days = 3\ncargo_prune_max_gb = 0\n',
            encoding="utf-8")
        with mock.patch.dict(os.environ, {"CARGO_TARGET_DIR": "/shared"}):
            settings = cargo_prune.load_settings()
        self.assertEqual(settings.targets, [Path("/shared"), Path("/extra")])
        self.assertEqual((settings.incremental_days, settings.artifact_days, settings.max_gb), (3, 30, 0))
        self.assertTrue(settings.enabled)

    def test_auto_is_off_when_the_settings_say_so_and_logs_instead_of_printing(self):
        target = self.root / "proj" / "target"
        write(target / "debug" / "deps" / f"libold-{HASH_A}.rlib", 10, 40, now=time.time())
        (self.root / "settings.toml").write_text(f'cargo_prune = false\ncargo_prune_targets = ["{target.as_posix()}"]\n',
                                                 encoding="utf-8")
        self.assertEqual(cargo_prune.main(["--auto"]), 0)
        self.assertTrue((target / "debug" / "deps" / f"libold-{HASH_A}.rlib").exists())
        (self.root / "settings.toml").write_text(f'cargo_prune_targets = ["{target.as_posix()}"]\n', encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            cargo_prune.main(["--auto"])
        self.assertEqual(out.getvalue(), "")
        self.assertFalse((target / "debug" / "deps" / f"libold-{HASH_A}.rlib").exists())
        self.assertIn("freed", (self.root / "heavy" / "cargo-prune.log").read_text(encoding="utf-8"))

    def test_without_a_shared_folder_the_project_target_is_used(self):
        member = self.root / "ws" / "crates" / "a"
        member.mkdir(parents=True)
        (member / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
        (self.root / "ws" / "Cargo.toml").write_text("[workspace]\n", encoding="utf-8")
        (self.root / "ws" / "target").mkdir()
        self.assertEqual(cargo_prune._project_target(member), [self.root / "ws" / "target"])
        self.assertEqual(cargo_prune._project_target(self.root), [])


class HeavyHookTests(unittest.TestCase):
    def test_cargo_commands_are_recognised(self):
        for command in ("cargo test", "CARGO_TARGET_DIR=/x cargo clippy -- -D warnings", "cd crate && cargo build",
                        "C:/Users/me/.cargo/bin/cargo.exe test"):
            self.assertTrue(heavy.mentions_cargo(command), command)
        for command in ("npm test", "echo cargo", "grep cargo Cargo.toml"):
            self.assertFalse(heavy.mentions_cargo(command), command)

    def test_a_cargo_command_starts_the_prune_in_the_background(self):
        with mock.patch.object(heavy.subprocess, "Popen") as popen, \
                mock.patch.object(heavy, "_run_summarized", return_value=0), \
                mock.patch.dict(os.environ, {"AW_HEAVY_HELD": ""}):
            heavy.run_heavy("bash", "cargo test")
            heavy.run_heavy("bash", "npm test")
        self.assertEqual(popen.call_count, 1)
        self.assertIn("--auto", popen.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
