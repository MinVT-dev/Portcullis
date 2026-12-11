# SPDX-License-Identifier: AGPL-3.0-or-later
"""Host and account checks that limit the damage if the bot's secrets or the bot itself are compromised.

Each check returns a ``Finding`` (ok, warn or bad, with a plain-words explanation). The same checks feed
the start-up warnings, ``python -m portcullis --check`` and the owner-only ``/admin security`` card, so the
three always agree.

* Full AMP access: the bot's AMP account holding ``>`` (everything) means a leaked bot password is a leaked
  panel. ``PORTCULLIS_FULL_GRANTS=warn|refuse|allow`` (default warn).
* Running as root or Administrator: a bug or a poisoned package then owns the whole machine.
  ``PORTCULLIS_RUN_AS_ADMIN=warn|refuse|allow`` (default warn).
* Private files (Linux and macOS): the database, state file, logs and ``.env`` are readable by their owner
  only, and the data folders are entered by their owner only. Windows relies on the user profile's ACL.
* Panel traffic over plain HTTP to a public address, and secrets kept in plain text in ``.env``.

Nothing here prints or returns a secret value.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from portcullis.config import Settings, plain_http_risk

MODES = ("warn", "refuse", "allow")
OK, WARN, BAD = "ok", "warn", "bad"
PRIVATE_FILE = 0o600
PRIVATE_DIR = 0o700


class HardeningRefused(Exception):
    """A check came out badly and its mode is ``refuse``: the bot must not start."""


@dataclass(frozen=True)
class Finding:
    key: str
    level: str  # ok, warn or bad
    title: str
    text: str  # one or two plain sentences, with the fix when there is a problem

    @property
    def problem(self) -> bool:
        return self.level != OK


def enforce(finding: Finding, mode: str, setting: str, warnings: list[str]) -> None:
    """Apply ``mode`` to a finding: warn adds it to ``warnings``, refuse raises, allow stays quiet."""
    if not finding.problem or mode == "allow":
        return
    if mode == "refuse":
        raise HardeningRefused(f"{finding.text} ({setting}=refuse stops the start. Set it to warn to start anyway.)")
    warnings.append(finding.text)


# ------------------------------------------------------------------------------ the AMP account


def is_full_access(grants: Sequence[str]) -> bool:
    """``>`` is the NATS wildcard for every subject: an admin account."""
    return any(g.strip() == ">" for g in grants)


def grants_finding(grants: Sequence[str] | None, error: str | None = None) -> Finding:
    if grants is None:
        return Finding("grants", WARN, "AMP account permissions",
                       f"Couldn't read the AMP account's permissions{': ' + error if error else ''}.")
    if is_full_access(grants):
        return Finding("grants", BAD, "AMP account permissions",
                       "The bot's AMP account has full admin access (`>`). If its password leaks, so does the whole "
                       "panel, every game server and every other user. Give it a role with only the servers and "
                       "powers the bot needs (docs/HARDENING.md).")
    if not grants:
        return Finding("grants", WARN, "AMP account permissions",
                       "The bot's AMP account has no permissions, so it can't see or control any server.")
    return Finding("grants", OK, "AMP account permissions", f"Limited: {len(grants)} grant(s), not full admin.")


# ------------------------------------------------------------------------------ the user it runs as


def running_as_admin() -> bool | None:
    """True for root on Linux and macOS or an elevated Administrator on Windows. None when unknown."""
    if os.name == "nt":
        try:
            import ctypes

            return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            return None
    geteuid = getattr(os, "geteuid", None)
    return geteuid() == 0 if geteuid is not None else None


def run_user_finding(admin: bool | None) -> Finding:
    if admin is None:
        return Finding("run_user", OK, "Runs as", "Couldn't tell whether this is an administrator account.")
    if admin:
        who = "Administrator (elevated)" if os.name == "nt" else "root"
        return Finding("run_user", BAD, "Runs as",
                       f"Portcullis is running as {who}. A bug or a bad package would then control the whole "
                       "machine. Run it as a normal user made just for it (docs/HARDENING.md).")
    return Finding("run_user", OK, "Runs as", "A normal user, not root or Administrator.")


# ------------------------------------------------------------------------------ private files


def posix() -> bool:
    return os.name == "posix"


def use_private_umask() -> int | None:
    """Files the bot creates from now on are readable by their owner only. Returns the old umask, or
    None on Windows, where the user profile's permissions decide."""
    return os.umask(0o077) if posix() else None


def own_folder(folder: Path, base: Path | None = None) -> bool:
    """Whether ``folder`` is a folder inside the bot's working folder (``data`` and ``data/logs`` by default).
    Only those get their permissions changed. A database set to ``/tmp/portcullis.db`` or ``portcullis.db`` must
    never make us change ``/tmp`` or the working folder itself."""
    try:
        here = (base or Path.cwd()).resolve()
        return folder.resolve() != here and folder.resolve().is_relative_to(here)
    except OSError:
        return False


def data_paths(settings: Settings, log_file: Path | None, state_file: Path | None, env_file: Path,
               base: Path | None = None) -> list[Path]:
    """Every file Portcullis writes (or keeps secrets in) and the folders of its own, whether or not they
    exist yet."""
    db = settings.database
    paths = [db, *(db.with_name(db.name + suffix) for suffix in ("-wal", "-shm", "-journal"))]
    paths += [db.parent] if own_folder(db.parent, base) else []
    if state_file is not None:
        paths += [state_file] + ([state_file.parent] if own_folder(state_file.parent, base) else [])
    if log_file is not None:
        paths += [log_file, *(log_file.with_name(f"{log_file.name}.{n}") for n in range(1, 51))]
        paths += [log_file.parent] if own_folder(log_file.parent, base) else []
    paths.append(env_file)
    seen: set[Path] = set()
    unique = []
    for path in paths:
        if path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


def loose(path: Path) -> bool:
    """True when group or others can read, write or enter it. Always False on Windows or if it isn't there."""
    if not posix():
        return False
    try:
        return bool(stat.S_IMODE(path.stat().st_mode) & 0o077)
    except OSError:
        return False


def tighten(paths: Iterable[Path]) -> list[Path]:
    """Make existing files owner-only (0600) and folders 0700. Returns what changed. Never raises: a
    file someone else owns can't be changed by us, and ``files_finding`` reports it instead."""
    changed: list[Path] = []
    if not posix():
        return changed
    for path in paths:
        try:
            if not loose(path):
                continue
            os.chmod(path, PRIVATE_DIR if path.is_dir() else PRIVATE_FILE)
            changed.append(path)
        except OSError:
            continue
    return changed


def files_finding(paths: Iterable[Path], names_only: bool = False) -> Finding:
    """``names_only`` shows file names instead of paths (for Discord, which shouldn't learn the folder layout)."""
    if not posix():
        return Finding("files", OK, "File permissions",
                       "Windows: the data folder is as private as your user profile. Keep it out of shared folders.")
    open_paths = [p for p in paths if loose(p)]
    if open_paths:
        names = ", ".join(f"`{p.name if names_only else p}`" for p in open_paths[:4]) + (
            f" and {len(open_paths) - 4} more" if len(open_paths) > 4 else "")
        return Finding("files", WARN, "File permissions",
                       f"Other users on this machine can read or enter: {names}. They hold the database, logs "
                       "and possibly secrets. Run `chmod -R go-rwx` on them, or restart: Portcullis does this itself "
                       "for files it owns.")
    return Finding("files", OK, "File permissions", "Database, state, logs and .env are owner-only.")


# ------------------------------------------------------------------------------ transport and secrets


def transport_finding(amp_url: str) -> Finding:
    """Never names the panel's host: the text also goes to Discord."""
    if plain_http_risk(amp_url):
        return Finding("transport", WARN, "Panel connection",
                       "AMP_URL uses plain http:// to an address that isn't private, so the bot's AMP password "
                       "and session token cross the network unencrypted. Put the panel behind https:// and use "
                       "that address.")
    if amp_url.lower().startswith("https://"):
        return Finding("transport", OK, "Panel connection", "HTTPS.")
    return Finding("transport", OK, "Panel connection", "Plain HTTP, but to a private or local address.")


def secrets_finding(settings: Settings) -> Finding:
    where = dict(settings.secret_sources)
    plain = [name for name, source in where.items() if source == ".env"]
    if plain:
        return Finding("secrets", WARN, "Secrets",
                       f"{' and '.join(plain)} {'is' if len(plain) == 1 else 'are'} in plain text in .env. Run "
                       "`python -m portcullis secrets migrate`.")
    names = {"environment": "environment variable", "file": "secret file", "keyring": "OS keyring"}
    parts = [f"{name}: {names.get(source, source)}" for name, source in where.items()]
    return Finding("secrets", OK, "Secrets", "; ".join(parts) or "No secrets found.")


def lock_finding(report: Any | None) -> Finding:
    """Whether the installed packages are the ones in ``requirements.lock`` (``ops.deps.Report`` or None)."""
    drift = list(getattr(report, "drift", None) or [])
    if drift:
        shown = ", ".join(drift[:4]) + (f" and {len(drift) - 4} more" if len(drift) > 4 else "")
        return Finding("lock", WARN, "Installed packages",
                       f"These differ from requirements.lock, so they were not checked against its hashes: {shown}. "
                       "Reinstall from the lock (docs/HARDENING.md).")
    if report is None:
        return Finding("lock", OK, "Installed packages", "Not checked since start.")
    return Finding("lock", OK, "Installed packages", "They match requirements.lock.")


def host_report(settings: Settings, log_file: Path | None, state_file: Path | None, env_file: Path,
                deps_report: Any | None = None, *, names_only: bool = False) -> list[Finding]:
    """The checks that need no panel login: who runs the bot, file permissions, HTTPS, where the secrets
    are kept and whether the installed packages match the lock."""
    paths = data_paths(settings, log_file, state_file, env_file)
    return [run_user_finding(running_as_admin()), files_finding(paths, names_only),
            transport_finding(settings.amp_url),
            secrets_finding(settings), lock_finding(deps_report)]
