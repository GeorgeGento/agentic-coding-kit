#!/usr/bin/env python3
"""Prune old Cargo build output, keep the fresh one. Python stdlib only.

Cargo never deletes its own build output: every feature combination, toolchain or
dependency update leaves another copy, and incremental caches pile up per crate.
This removes what has not been rebuilt for a while; a removed unit only means
that crate compiles again the next time it is needed. Nothing else is touched.

Usage:
    python cargo_prune.py [--target DIR]... [--incremental-days N]
                          [--artifact-days N] [--max-gb N] [--dry-run] [--auto]

    --target DIR          a Cargo target folder (repeatable). Default: $CARGO_TARGET_DIR
                          and `cargo_prune_targets` from the settings.
    --incremental-days N  incremental caches untouched for N days go (default 7)
    --artifact-days N     compiled crates untouched for N days go (default 30)
    --max-gb N            then, oldest first, until each target folder is under N GB
                          (default 80; 0 = no cap)
    --dry-run             print what would go, delete nothing
    --auto                what the heavy queue runs before a cargo command: at most
                          once a day (stamp in the queue folder), quiet unless it freed
                          space, off when `cargo_prune = false` in the settings

Settings (AW_SETTINGS, default ~/.agent-memory/settings.toml), all optional:
    cargo_prune = true | false, cargo_prune_targets = ["..."],
    cargo_prune_incremental_days, cargo_prune_artifact_days, cargo_prune_max_gb

A profile folder (`debug`, `release`, `<triple>/debug`, ...) is pruned only while
this script holds Cargo's own `.cargo-lock` for it: a build running there is never
disturbed (that profile is skipped), and a build starting meanwhile waits.

Age is the newest modification time inside a unit. Cargo does not rewrite a unit
that is still fresh, so a crate used every day but not rebuilt for N days goes too
and compiles once more: the price of keeping the folder bounded.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

IS_WINDOWS = os.name == "nt"
if IS_WINDOWS:
    import msvcrt
else:
    import fcntl

ENV_SETTINGS = "AW_SETTINGS"
ENV_HEAVY_DIR = "AW_HEAVY_DIR"
DEFAULT_SETTINGS = Path.home() / ".agent-memory" / "settings.toml"
DEFAULT_HEAVY_DIR = Path.home() / ".agent-workflows" / "heavy"
STAMP_NAME = "cargo-prune.stamp"
DAY_SECONDS = 86_400
GB = 1024**3
DEFAULT_INCREMENTAL_DAYS = 7
DEFAULT_ARTIFACT_DAYS = 30
DEFAULT_MAX_GB = 80
CARGO_LOCK = ".cargo-lock"
PROFILE_MARKERS = ("deps", "incremental", ".fingerprint")
# `<name>-<16 hex>` (deps files, fingerprint and build folders share it for one compiled unit).
UNIT_HASH = re.compile(r"-([0-9a-f]{16})(?=\.|$)")


@dataclass
class Unit:
    """Something pruned as a whole: one incremental cache, or one compiled crate (its files and folders)."""

    kind: str  # "incremental" | "artifact"
    key: str
    paths: list[Path] = field(default_factory=list)
    mtime: float = 0.0
    size: int = 0


@dataclass
class Settings:
    enabled: bool = True
    targets: list[Path] = field(default_factory=list)
    incremental_days: float = DEFAULT_INCREMENTAL_DAYS
    artifact_days: float = DEFAULT_ARTIFACT_DAYS
    max_gb: float = DEFAULT_MAX_GB


# --- scanning -------------------------------------------------------------------
def _walk_stats(path: Path) -> tuple[float, int]:
    """Newest mtime and total size of a file or a folder tree (unreadable entries are skipped)."""
    try:
        if path.is_file() or path.is_symlink():
            st = path.lstat()
            return st.st_mtime, st.st_size
        newest, total = path.stat().st_mtime, 0
    except OSError:
        return 0.0, 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                st = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            newest, total = max(newest, st.st_mtime), total + st.st_size
    return newest, total


def _add(unit: Unit, path: Path) -> None:
    mtime, size = _walk_stats(path)
    unit.paths.append(path)
    unit.mtime, unit.size = max(unit.mtime, mtime), unit.size + size


def _children(folder: Path) -> list[Path]:
    try:
        return list(folder.iterdir())
    except OSError:
        return []


def scan_profile(profile: Path) -> list[Unit]:
    """The units of one profile folder: each incremental cache, and each compiled crate grouped by its hash."""
    units: list[Unit] = []
    for cache in _children(profile / "incremental"):
        unit = Unit("incremental", f"incremental/{cache.name}")
        _add(unit, cache)
        units.append(unit)
    artifacts: dict[str, Unit] = {}
    for sub in ("deps", ".fingerprint", "build"):
        for entry in _children(profile / sub):
            match = UNIT_HASH.search(entry.name)
            key = match.group(1) if match else f"{sub}/{entry.name}"
            _add(artifacts.setdefault(key, Unit("artifact", key)), entry)
    return units + list(artifacts.values())


def profiles_of(target: Path) -> list[Path]:
    """`target/<profile>` and `target/<triple>/<profile>` folders that hold Cargo output."""
    found = []
    for child in _children(target):
        if not child.is_dir():
            continue
        if any((child / m).is_dir() for m in PROFILE_MARKERS):
            found.append(child)
            continue
        found.extend(g for g in _children(child) if g.is_dir() and any((g / m).is_dir() for m in PROFILE_MARKERS))
    return sorted(found)


# --- planning -------------------------------------------------------------------
def plan(units: list[Unit], now: float, incremental_days: float, artifact_days: float,
         max_bytes: int, other_bytes: int = 0) -> list[Unit]:
    """The units to delete: too old for their kind, then the oldest until `units` plus `other_bytes` fit `max_bytes`
    (0 = no cap). Pure."""
    limits = {"incremental": incremental_days * DAY_SECONDS, "artifact": artifact_days * DAY_SECONDS}
    doomed = [u for u in units if now - u.mtime > limits[u.kind]]
    if max_bytes > 0:
        gone = {id(u) for u in doomed}
        kept = sorted((u for u in units if id(u) not in gone), key=lambda u: u.mtime)
        total = other_bytes + sum(u.size for u in kept)
        for unit in kept:
            if total <= max_bytes:
                break
            doomed.append(unit)
            total -= unit.size
    return doomed


# --- locking and deleting -------------------------------------------------------
def _try_lock(path: Path):
    """Cargo's lock of a profile folder, taken without waiting; None while a build holds it."""
    try:
        handle = open(path, "a+b")
    except OSError:
        return None
    try:
        if IS_WINDOWS:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError:
        handle.close()
        return None


def _unlock(handle) -> None:
    try:
        if IS_WINDOWS:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def _delete(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            path.unlink()
        except OSError:
            pass  # a file in use stays; the next run tries again


@dataclass
class Report:
    freed: int = 0
    units: int = 0
    skipped: list[Path] = field(default_factory=list)
    before: int = 0
    # kind -> [units, bytes]
    by_kind: dict[str, list[int]] = field(default_factory=dict)


def prune_target(target: Path, settings: Settings, now: float, dry_run: bool) -> Report:
    """Prunes one target folder, profile by profile, each under Cargo's lock; a busy profile is skipped."""
    report = Report()
    profiles = profiles_of(target)
    scanned = {p: scan_profile(p) for p in profiles}
    report.before = sum(u.size for units in scanned.values() for u in units)
    max_bytes = int(settings.max_gb * GB)
    # The cap is for the whole target folder: plan across its profiles, then delete per profile under its lock.
    everything = [u for units in scanned.values() for u in units]
    doomed = {id(u) for u in plan(everything, now, settings.incremental_days, settings.artifact_days, max_bytes)}
    for profile, units in scanned.items():
        chosen = [u for u in units if id(u) in doomed]
        if not chosen:
            continue
        lock = None if dry_run else _try_lock(profile / CARGO_LOCK)
        if not dry_run and lock is None:
            report.skipped.append(profile)
            continue
        try:
            for unit in chosen:
                if not dry_run:
                    for path in unit.paths:
                        _delete(path)
                report.freed += unit.size
                report.units += 1
                kind = report.by_kind.setdefault(unit.kind, [0, 0])
                kind[0] += 1
                kind[1] += unit.size
        finally:
            if lock is not None:
                _unlock(lock)
    return report


# --- settings and CLI -----------------------------------------------------------
def _number(value: object, default: float) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else default


def load_settings() -> Settings:
    path = Path(os.environ.get(ENV_SETTINGS) or DEFAULT_SETTINGS)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        data = {}
    targets = [Path(os.path.expandvars(str(t))).expanduser() for t in data.get("cargo_prune_targets", []) if t]
    env_target = os.environ.get("CARGO_TARGET_DIR")
    if env_target:
        targets.insert(0, Path(env_target))
    return Settings(
        enabled=data.get("cargo_prune", True) is not False,
        targets=list(dict.fromkeys(targets)),
        incremental_days=_number(data.get("cargo_prune_incremental_days"), DEFAULT_INCREMENTAL_DAYS),
        artifact_days=_number(data.get("cargo_prune_artifact_days"), DEFAULT_ARTIFACT_DAYS),
        max_gb=_number(data.get("cargo_prune_max_gb"), DEFAULT_MAX_GB),
    )


def _heavy_dir() -> Path:
    return Path(os.environ.get(ENV_HEAVY_DIR) or DEFAULT_HEAVY_DIR)


def _stamp_path() -> Path:
    return _heavy_dir() / STAMP_NAME


def _log_auto(line: str) -> None:
    """An automatic run has no console: its result goes to `<queue folder>/cargo-prune.log` (last 50 lines kept)."""
    log = _heavy_dir() / "cargo-prune.log"
    try:
        lines = log.read_text(encoding="utf-8").splitlines()[-49:] if log.exists() else []
        stamp = time.strftime("%Y-%m-%d %H:%M")
        log.write_text("\n".join([*lines, f"{stamp} {line}"]) + "\n", encoding="utf-8")
    except OSError:
        pass


def due(now: float) -> bool:
    """Whether the daily automatic run is due; marks it as done when it is (so two callers do not both run)."""
    stamp = _stamp_path()
    try:
        if now - stamp.stat().st_mtime < DAY_SECONDS:
            return False
    except OSError:
        pass
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        os.utime(stamp, (now, now))
    except OSError:
        return False
    return True


def _project_target(start: Path) -> list[Path]:
    """Without a shared target folder: the `target` folder of the nearest Cargo project at or above `start`."""
    for folder in (start, *start.parents):
        if (folder / "Cargo.toml").is_file() and (folder / "target").is_dir():
            return [folder / "target"]
    return []


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="cargo_prune.py", description="Prune old Cargo build output.")
    parser.add_argument("--target", action="append", type=Path, default=[])
    parser.add_argument("--incremental-days", type=float)
    parser.add_argument("--artifact-days", type=float)
    parser.add_argument("--max-gb", type=float)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--auto", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = _parse(argv)
    settings = load_settings()
    now = time.time()
    if args.auto and (not settings.enabled or not due(now)):
        return 0
    for name in ("incremental_days", "artifact_days", "max_gb"):
        value = getattr(args, name)
        if value is not None:
            setattr(settings, name, max(0.0, value))
    targets = args.target or settings.targets or _project_target(Path.cwd())
    if not targets:
        print("cargo_prune: no target folder (set CARGO_TARGET_DIR, cargo_prune_targets or --target)", file=sys.stderr)
        return 0 if args.auto else 2
    for target in targets:
        if target.is_dir():
            line = _summary(target, prune_target(target, settings, now, args.dry_run), args.dry_run)
            if args.auto:
                _log_auto(line)
            else:
                print(line)
    return 0


def _summary(target: Path, report: Report, dry_run: bool) -> str:
    """One line per target: what went (or would go), per kind, and the profiles skipped while a build ran."""
    verb = "would free" if dry_run else "freed"
    kinds = ", ".join(f"{kind} {n} units {size / GB:.1f} GB" for kind, (n, size) in sorted(report.by_kind.items()))
    line = f"cargo_prune: {target}: {verb} {report.freed / GB:.1f} of {report.before / GB:.1f} GB"
    if kinds:
        line += f" ({kinds})"
    if report.skipped:
        line += f"; skipped while building: {', '.join(str(p.relative_to(target)) for p in report.skipped)}"
    return line


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
