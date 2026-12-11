# SPDX-License-Identifier: AGPL-3.0-or-later
"""Host and account hardening: full-admin AMP account, run user, file permissions, transport, secrets."""

from __future__ import annotations

import io
import os
import stat
from pathlib import Path
from typing import Any

import pytest

import portcullis.__main__ as entry
from portcullis.config import ConfigError, Settings
from portcullis.ops import hardening
from portcullis.ops.check import host_findings, run_checks
from portcullis.ops.hardening import (
    BAD,
    OK,
    WARN,
    HardeningRefused,
    data_paths,
    enforce,
    files_finding,
    grants_finding,
    is_full_access,
    loose,
    run_user_finding,
    secrets_finding,
    tighten,
    transport_finding,
)
from portcullis.ops.settings import Checked, OpsSettings, check

posix_only = pytest.mark.skipif(os.name != "posix", reason="owner-only permissions are a Linux/macOS thing")

SECRET = "hunter2-very-secret"
GOOD_ENV = {"AMP_URL": "http://192.168.1.10:8443", "AMP_USERNAME": "bot", "AMP_PASSWORD": SECRET,
            "DISCORD_TOKEN": "discord.token.value", "DISCORD_GUILD_ID": "123", "PORTCULLIS_OWNER_IDS": "1"}


def settings_for(tmp_path: Path, **kw: Any) -> Settings:
    base: dict[str, Any] = {"amp_url": "http://192.168.1.10:8443", "amp_username": "bot", "amp_password": SECRET,
                            "discord_token": "t", "guild_id": 1, "owner_ids": (1,), "database": tmp_path / "bot.db"}
    return Settings(**(base | kw))


# ------------------------------------------------------------------------------ the AMP account


def test_full_access_means_the_wildcard_grant() -> None:
    assert is_full_access([">"])
    assert is_full_access(["Instance.view", " > "])
    assert not is_full_access(["Instance.view", "Instance.Start"])
    assert not is_full_access([])


def test_grants_finding_levels() -> None:
    assert grants_finding([">"]).level == BAD
    assert grants_finding(["a.b"]).level == OK
    assert grants_finding([]).level == WARN
    unknown = grants_finding(None, "timed out")
    assert unknown.level == WARN and "timed out" in unknown.text


def test_full_admin_text_points_at_the_guide() -> None:
    assert "docs/HARDENING.md" in grants_finding([">"]).text


# ------------------------------------------------------------------------------ enforce


def test_enforce_warn_adds_the_text_and_continues() -> None:
    warnings: list[str] = []
    enforce(grants_finding([">"]), "warn", "PORTCULLIS_FULL_GRANTS", warnings)
    assert len(warnings) == 1 and "full admin" in warnings[0]


def test_enforce_refuse_raises_and_names_the_setting() -> None:
    with pytest.raises(HardeningRefused, match="PORTCULLIS_FULL_GRANTS=refuse"):
        enforce(grants_finding([">"]), "refuse", "PORTCULLIS_FULL_GRANTS", [])


def test_enforce_allow_is_silent_and_ok_never_complains() -> None:
    warnings: list[str] = []
    enforce(grants_finding([">"]), "allow", "X", warnings)
    enforce(grants_finding(["a.b"]), "refuse", "X", warnings)
    assert warnings == []


# ------------------------------------------------------------------------------ run user


def test_run_user_finding() -> None:
    assert run_user_finding(True).level == BAD
    assert run_user_finding(False).level == OK
    assert run_user_finding(None).level == OK  # unknown is not an accusation


@posix_only
def test_running_as_admin_follows_geteuid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert hardening.running_as_admin() is True
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert hardening.running_as_admin() is False


# ------------------------------------------------------------------------------ files


def test_data_paths_cover_database_state_logs_and_env(tmp_path: Path) -> None:
    s = settings_for(tmp_path)
    paths = data_paths(s, tmp_path / "logs" / "bot.log", tmp_path / "state" / "state.json", tmp_path / ".env")
    names = {p.name for p in paths}
    assert {"bot.db", "bot.db-wal", "bot.db-shm", "state.json", "bot.log", "bot.log.1", ".env"} <= names
    assert len(paths) == len(set(paths))
    none = data_paths(s, None, None, tmp_path / ".env")
    assert not any("state" in str(p) or "logs" in str(p) for p in none)


def test_only_the_bots_own_folders_are_ever_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "app"
    (work / "data").mkdir(parents=True)
    monkeypatch.chdir(work)
    shared = tmp_path / "shared"

    def paths_for(db: Path, log: Path | None = None) -> list[Path]:
        return data_paths(settings_for(tmp_path, database=db), log, None, work / ".env", base=work)

    # The default layout: data/ and data/logs/ are ours.
    inside = paths_for(work / "data" / "bot.db", work / "data" / "logs" / "bot.log")
    assert work / "data" in inside and work / "data" / "logs" in inside
    assert work not in inside and tmp_path not in inside
    # A database in the working folder itself or somewhere shared: the files count, their folders don't.
    for db in (Path("bot.db"), work / "bot.db", shared / "bot.db"):
        found = paths_for(db, db.with_name("bot.log"))
        assert db in found
        assert not {work, Path("."), shared, tmp_path} & set(found)


@posix_only
def test_loose_and_tighten(tmp_path: Path) -> None:
    folder = tmp_path / "data"
    folder.mkdir()
    db = folder / "bot.db"
    db.write_text("x")
    os.chmod(folder, 0o755)
    os.chmod(db, 0o644)
    assert loose(folder) and loose(db)
    changed = tighten([folder, db, tmp_path / "missing"])
    assert set(changed) == {folder, db}
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE(db.stat().st_mode) == 0o600
    assert tighten([folder, db]) == []  # nothing left to do
    assert not loose(tmp_path / "missing")


@posix_only
def test_tighten_keeps_the_owners_access(tmp_path: Path) -> None:
    f = tmp_path / "state.json"
    f.write_text("{}")
    os.chmod(f, 0o664)
    tighten([f])
    assert f.read_text() == "{}"  # still readable and writable by us
    f.write_text("{1}")


@posix_only
def test_files_finding_names_loose_paths_but_not_contents(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(f"AMP_PASSWORD={SECRET}\n")
    os.chmod(env, 0o644)
    finding = files_finding([env])
    assert finding.level == WARN and ".env" in finding.text
    assert SECRET not in finding.text
    os.chmod(env, 0o600)
    assert files_finding([env]).level == OK


@posix_only
def test_files_finding_shortens_a_long_list(tmp_path: Path) -> None:
    files = []
    for n in range(6):
        f = tmp_path / f"f{n}"
        f.write_text("x")
        os.chmod(f, 0o644)
        files.append(f)
    assert "and 2 more" in files_finding(files).text


@posix_only
def test_private_umask_makes_new_files_owner_only(tmp_path: Path) -> None:
    old = hardening.use_private_umask()
    assert old is not None
    try:
        f = tmp_path / "new.db"
        f.write_text("x")
        d = tmp_path / "sub"
        d.mkdir()
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
        assert stat.S_IMODE(d.stat().st_mode) == 0o700
    finally:
        os.umask(old)


def test_windows_is_never_reported_loose(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(hardening, "posix", lambda: False)
    f = tmp_path / "x"
    f.write_text("x")
    assert not loose(f)
    assert tighten([f]) == []
    assert files_finding([f]).level == OK
    assert hardening.use_private_umask() is None


# ------------------------------------------------------------------------------ transport and secrets


def test_transport_finding_never_names_the_host() -> None:
    assert "panel.example.org" not in transport_finding("http://panel.example.org:8080").text


@posix_only
def test_files_finding_can_show_names_only(tmp_path: Path) -> None:
    f = tmp_path / "private-folder" / "bot.db"
    f.parent.mkdir()
    f.write_text("x")
    os.chmod(f, 0o644)
    assert "private-folder" in files_finding([f]).text
    assert "private-folder" not in files_finding([f], names_only=True).text


def test_transport_finding() -> None:
    assert transport_finding("https://amp.example.com").level == OK
    assert transport_finding("http://192.168.1.10:8443").level == OK
    bad = transport_finding("http://amp.example.com:8080")
    assert bad.level == WARN and "https://" in bad.text


def test_secrets_finding_flags_env_only(tmp_path: Path) -> None:
    plain = settings_for(tmp_path, secret_sources=(("AMP_PASSWORD", ".env"), ("DISCORD_TOKEN", "keyring")))
    finding = secrets_finding(plain)
    assert finding.level == WARN and "AMP_PASSWORD" in finding.text and "DISCORD_TOKEN" not in finding.text
    safe = settings_for(tmp_path, secret_sources=(("AMP_PASSWORD", "keyring"), ("DISCORD_TOKEN", "environment")))
    assert secrets_finding(safe).level == OK
    assert SECRET not in secrets_finding(plain).text


def test_lock_finding() -> None:
    from types import SimpleNamespace

    assert hardening.lock_finding(None).level == OK
    assert hardening.lock_finding(SimpleNamespace(drift=[])).level == OK
    drifted = hardening.lock_finding(SimpleNamespace(drift=["aiohttp 3.9.0 (lock has 3.14.5)"]))
    assert drifted.level == WARN and "aiohttp" in drifted.text


# ------------------------------------------------------------------------------ settings and wiring


def test_settings_accept_the_three_modes_and_default_to_warn() -> None:
    checked = check(GOOD_ENV, env_file=None)
    assert checked.ops.full_grants == "warn" and checked.ops.run_as_admin == "warn"
    for mode in ("warn", "refuse", "allow"):
        got = check(GOOD_ENV | {"PORTCULLIS_FULL_GRANTS": mode, "PORTCULLIS_RUN_AS_ADMIN": mode}, env_file=None)
        assert got.ops.full_grants == mode and got.ops.run_as_admin == mode


def test_settings_reject_other_modes() -> None:
    with pytest.raises(ConfigError, match="PORTCULLIS_FULL_GRANTS"):
        check(GOOD_ENV | {"PORTCULLIS_FULL_GRANTS": "sometimes"}, env_file=None)


class FakePort:
    def __init__(self, grants: list[str] | Exception) -> None:
        self.grants = grants

    async def permissions(self) -> list[str]:
        if isinstance(self.grants, Exception):
            raise self.grants
        return self.grants


async def test_check_account_warns_refuses_or_stays_quiet() -> None:
    warnings: list[str] = []
    await entry.check_account(FakePort([">"]), OpsSettings(), warnings)  # type: ignore[arg-type]
    assert len(warnings) == 1
    with pytest.raises(HardeningRefused):
        await entry.check_account(FakePort([">"]), OpsSettings(full_grants="refuse"), [])  # type: ignore[arg-type]
    quiet: list[str] = []
    await entry.check_account(FakePort([">"]), OpsSettings(full_grants="allow"), quiet)  # type: ignore[arg-type]
    await entry.check_account(FakePort(["a.b"]), OpsSettings(), quiet)  # type: ignore[arg-type]
    assert quiet == []


async def test_check_account_ignores_an_unreadable_permission_list() -> None:
    warnings: list[str] = []
    port = FakePort(OSError("down"))
    await entry.check_account(port, OpsSettings(full_grants="refuse"), warnings)  # type: ignore[arg-type]
    assert warnings == []  # not being able to read them never stops the bot


async def test_dry_run_prints_host_findings_without_secrets(tmp_path: Path) -> None:
    checked = Checked(settings_for(tmp_path), OpsSettings(), [])
    out = io.StringIO()

    async def fine(_c: Checked, _r: Any) -> tuple[bool, str]:
        return True, "ok"

    await run_checks(checked, offline=True, stream=out, panel=fine, discord_check=fine)
    text = out.getvalue()
    assert "Runs as:" in text and "File permissions:" in text and "Panel connection:" in text
    assert SECRET not in text


def test_host_findings_has_the_five_checks(tmp_path: Path) -> None:
    keys = [f.key for f in host_findings(Checked(settings_for(tmp_path), OpsSettings(), []))]
    assert keys == ["run_user", "files", "transport", "secrets", "lock"]
