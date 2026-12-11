# SPDX-License-Identifier: AGPL-3.0-or-later
"""Write ``requirements.lock``: every package the bot installs, at an exact version, with sha256 hashes.

    python tools/lock.py              # resolve again, using releases at least 7 days old
    python tools/lock.py --days 14    # a longer wait before a new release is trusted
    python tools/lock.py --check      # only verify the lock file in the repository (no network)

Why: ``pyproject.toml`` names version *ranges*. Without a lock, a poisoned release inside a range
(the PyPI worm of May 2026 did exactly this) is installed on the machine that holds the bot's Discord
token and AMP password. With the lock, ``pip install --require-hashes`` accepts only the files whose
hashes are written here, and the start-up check (``portcullis/ops/deps.py``) installs nothing else.
The 7-day wait gives the registry time to pull a hijacked release before it can land in the lock.

The lock covers Windows, Linux and macOS and Python 3.11 and later in one file (markers say which pin
applies where). It needs ``uv`` (``pip install uv``) only to *write* it; installing it needs only pip.
Review the diff like code: a new package name, or a version that jumped, deserves a look.
"""

from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
LOCK = ROOT / "requirements.lock"
BUILD = ROOT / "requirements-build.in"  # setuptools, so installing the project needs no unpinned download
EXTRAS = ("voice",)  # optional groups the bot installs too (portcullis/ops/deps.py OPTIONAL_EXTRAS)


def compile_lock(days: int, now: dt.datetime | None = None) -> int:
    uv = shutil.which("uv")
    if uv is None:
        print("uv is not installed. Run: python -m pip install uv", file=sys.stderr)
        return 2
    now = now or dt.datetime.now(dt.UTC)
    cutoff = (now - dt.timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    stamp = cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
    cmd = [uv, "pip", "compile", str(ROOT / "pyproject.toml"), str(BUILD), "--universal", "--generate-hashes",
           "--python-version", "3.11", "--no-header", "--exclude-newer", stamp, "--output-file", str(LOCK)]
    for extra in EXTRAS:
        cmd += ["--extra", extra]
    done = subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL)  # uv also prints the file; skip that
    if done.returncode:
        return done.returncode
    body = LOCK.read_text(encoding="utf-8")
    header = (
        "# Written by tools/lock.py. Do not edit by hand: run `python tools/lock.py` instead.\n"
        f"# Only releases published before {stamp} are used.\n"
        "# Install with: python -m pip install --require-hashes --no-deps --only-binary=:all: -r requirements.lock\n"
        "# Why this file exists: tools/lock.py and docs/SETUP.md.\n"
    )
    LOCK.write_text(header + body, encoding="utf-8")
    print(f"Wrote {LOCK.name}: cutoff {stamp}.")
    return check_lock()


def check_lock() -> int:
    """No network: the lock exists, every pin has a hash, and it covers what pyproject needs."""
    sys.path.insert(0, str(ROOT))
    from portcullis.ops import deps

    if not LOCK.is_file():
        print(f"{LOCK.name} is missing. Run: python tools/lock.py", file=sys.stderr)
        return 1
    entries = deps.parse_lock(LOCK.read_text(encoding="utf-8"))
    problems = deps.lock_problems(entries)
    required, optional = deps.load_requirements(ROOT / "pyproject.toml")
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    pinned = {canonicalize_name(e.name) for e in entries}
    build = [ln.strip() for ln in BUILD.read_text(encoding="utf-8").splitlines() if ln.strip() and ln[0] != "#"]
    for text in [*required, *optional, *build]:
        req = Requirement(text)
        if req.marker is not None and not req.marker.evaluate({"extra": ""}):
            continue
        if canonicalize_name(req.name) not in pinned:
            problems.append(f"{req.name} is needed (pyproject.toml or {BUILD.name}) but not in {LOCK.name}")
        else:
            version = next(e.version for e in entries if canonicalize_name(e.name) == canonicalize_name(req.name))
            if req.specifier and not req.specifier.contains(version, prereleases=True):
                problems.append(f"{req.name}=={version} in {LOCK.name} breaks the {req.specifier} wanted for it")
    for problem in problems:
        print(f"PROBLEM {problem}", file=sys.stderr)
    if not problems:
        print(f"{LOCK.name}: {len(entries)} pins, all hashed, all needed packages covered.")
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=7, help="only use releases at least this many days old")
    ap.add_argument("--check", action="store_true", help="verify the existing lock, without network or uv")
    args = ap.parse_args(argv)
    return check_lock() if args.check else compile_lock(args.days)


if __name__ == "__main__":
    sys.exit(main())
