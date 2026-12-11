# SPDX-License-Identifier: AGPL-3.0-or-later
# ruff: noqa: F811  (pytest fixtures db and h are imported from test_bot)
"""``/admin lockdown`` (only owners keep any power) and ``/admin security`` (the self-check card)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from portcullis.bot.base import LOCKDOWN_KEY, Access, Ctx
from portcullis.bot.guard import STAFF_CHANNEL
from portcullis.bot.security import security_embed
from portcullis.bot.server import QUICK_KEY, START_KEY
from portcullis.core.types import PowerAction, ServerId, ServerState
from portcullis.ops.hardening import BAD, OK, WARN, Finding
from tests.fakes.discord import FakeChannel, FakeInteraction, FakeMember, FakeRole
from tests.test_bot import CREATIVE, OPERATOR_ROLE, OWNER, SURVIVAL, Harness, admin, db, h, member, operator, owner  # noqa: F401

GRANTED_ROLE = 700


async def lock(h: Harness, on: bool = True) -> str:
    i = FakeInteraction(owner())
    await h.m.admin.lockdown(i, "on" if on else "off")
    return i.text


def test_access_in_lockdown_keeps_only_the_owners() -> None:
    access = Access(frozenset({OWNER}), frozenset({OPERATOR_ROLE}))
    op = FakeMember(30, roles=[FakeRole(OPERATOR_ROLE)])
    adm, boss = FakeMember(40, manage_guild=True), FakeMember(OWNER)
    assert access.is_mod(op) and access.is_admin(adm)
    access.lock.on = True
    assert not access.is_mod(op) and not access.is_admin(adm)
    assert access.lockdown_blocks(op) and not access.lockdown_blocks(boss)
    assert access.is_mod(boss) and access.is_admin(boss) and access.is_owner(boss)
    access.lock.on = False
    assert access.is_mod(op) and access.is_admin(adm)


async def test_lockdown_stops_every_kind_of_staff_member(h: Harness) -> None:
    await h.ctx.settings.set("role_grants", {"power": [GRANTED_ROLE]})
    await h.ctx.settings.set("operator_roles", [GRANTED_ROLE + 1], scope=SURVIVAL)
    granted = FakeMember(50, roles=[FakeRole(GRANTED_ROLE)])
    server_op = FakeMember(51, roles=[FakeRole(GRANTED_ROLE + 1)])
    staff = (operator(), admin(), granted, server_op)
    for user in (operator(), granted, server_op):
        assert await h.ctx.is_staff(user)
    assert await h.ctx.allowed(granted, "server.power.start", SURVIVAL)
    assert await h.ctx.allowed(server_op, "server.power.start", SURVIVAL)
    assert "on" in await lock(h)
    for user in staff:
        assert not await h.ctx.allowed(user, "server.power.start", SURVIVAL)
        assert not await h.ctx.is_staff(user)
        assert h.ctx.lockdown_blocks(user)
    assert await h.ctx.allowed(owner(), "server.power.start", SURVIVAL) and not h.ctx.lockdown_blocks(owner())
    assert not await h.ctx.sees_hidden(operator(), "f" * 32)


async def test_a_locked_operator_is_refused_and_audited(h: Harness) -> None:
    await lock(h)
    i = FakeInteraction(operator())
    await h.m.server.server_power(i, "Survival", "stop")
    assert "operator role" in i.text and h.port.power_calls == []
    assert [e.action for e in await h.ctx.audit.query(result="denied")] == ["server.power.stop"]
    i = FakeInteraction(admin())
    await h.m.admin.diagnostics(i)
    assert "Manage Server" in i.text
    i = FakeInteraction(owner())
    await h.m.server.server_power(i, "Survival", "stop")
    assert h.port.power_calls == [] and i.embed is not None  # asks first, as always


async def test_members_cannot_start_a_server_in_lockdown(h: Harness) -> None:
    await h.ctx.settings.set(START_KEY, True, scope=CREATIVE)
    await lock(h)
    h.port.servers[ServerId(CREATIVE)].state = ServerState.STOPPED
    i = FakeInteraction(member())
    await h.m.server.server_status(i, "Creative")
    assert "view" not in i.replies[-1]
    row = await h.ctx.servers.find("Creative")
    assert row is not None
    i = FakeInteraction(member())
    await h.m.server.do_power(i, row, PowerAction.START)
    assert "operator role" in i.text and h.port.power_calls == []
    await lock(h, on=False)
    i = FakeInteraction(member())
    await h.m.server.server_status(i, "Creative")
    assert [b.label for b in i.replies[-1]["view"].children] == ["Start"]


async def test_only_owners_can_switch_it(h: Harness) -> None:
    for user in (admin(), operator(), member()):
        i = FakeInteraction(user)
        await h.m.admin.lockdown(i, "on")
        assert "Only the bot's owners" in i.text
    assert not h.ctx.locked and await h.ctx.settings.get(LOCKDOWN_KEY) is None
    assert len(await h.ctx.audit.query(result="denied")) == 3


async def test_on_off_status_audit_and_staff_channel(h: Harness) -> None:
    staff = FakeChannel(77)
    h.client.channels[77] = staff
    h.client.cached.add(77)
    await h.ctx.settings.set(STAFF_CHANNEL, 77)
    assert "**on**" in await lock(h)
    assert h.ctx.locked and (await h.ctx.settings.get(LOCKDOWN_KEY))["by"] == OWNER
    assert "already on" in await lock(h)
    i = FakeInteraction(owner())
    await h.m.admin.lockdown(i, "status")
    assert "on" in i.text
    assert "**off**" in await lock(h, on=False)
    assert not h.ctx.locked and await h.ctx.settings.get(LOCKDOWN_KEY) is None
    assert "already off" in await lock(h, on=False)
    assert [e.action for e in reversed(await h.ctx.audit.query(action_prefix="admin.lockdown"))] == \
        ["admin.lockdown.on", "admin.lockdown.off"]
    titles = [m["embed"].title for m in staff.sent if m.get("embed")]
    assert titles == ["Lockdown on", "Lockdown off"]


async def test_lockdown_survives_a_restart(h: Harness, db: Any) -> None:
    await lock(h)
    restarted = Ctx(h.port, db, Access(frozenset({OWNER}), frozenset({OPERATOR_ROLE})), h.ctx.guild_id)
    assert not restarted.locked
    assert await restarted.load_lockdown() is True
    assert restarted.locked and restarted.access.lock.by == OWNER and restarted.access.lock.at
    await lock(h, on=False)
    again = Ctx(h.port, db, Access(frozenset({OWNER}), frozenset()), h.ctx.guild_id)
    assert await again.load_lockdown() is False


async def test_a_garbled_stored_value(h: Harness) -> None:
    await h.ctx.settings.set(LOCKDOWN_KEY, {"by": "x"})
    assert await h.ctx.load_lockdown() is True and h.ctx.access.lock.by is None  # a record exists: stay locked
    await h.ctx.settings.set(LOCKDOWN_KEY, "yes")
    assert await h.ctx.load_lockdown() is False


# ------------------------------------------------------------------------------ /admin security


def guild(*roles: Any, bot_admin: bool = False) -> SimpleNamespace:
    me = SimpleNamespace(guild_permissions=SimpleNamespace(administrator=bot_admin))
    return SimpleNamespace(me=me, roles=list(roles))


def role(rid: int, *, manage_guild: bool = False, managed: bool = False, **perms: bool) -> SimpleNamespace:
    return SimpleNamespace(id=rid, managed=managed, is_default=lambda: False,
                           permissions=SimpleNamespace(manage_guild=manage_guild, **perms))


def fields(embed: Any) -> dict[str, str]:
    return {f.name: f.value for f in embed.fields}


async def test_security_card_is_owner_only_and_audited(h: Harness) -> None:
    i = FakeInteraction(admin())
    await h.m.admin.security(i)
    assert "Only the bot's owners" in i.text
    i = FakeInteraction(owner())
    i.guild = guild()  # type: ignore[assignment]
    await h.m.admin.security(i)
    assert i.embed.title == "Portcullis security check"
    assert [(e.action, e.result) for e in await h.ctx.audit.query(action_prefix="admin.security")] == \
        [("admin.security", "ok"), ("admin.security", "denied")]


async def test_security_card_flags_full_grants_and_lists_quick_commands(h: Harness) -> None:
    await h.ctx.settings.set(QUICK_KEY, [{"label": "Op", "command": "op Mallory"}], scope=SURVIVAL)
    embed = await security_embed(h.ctx, guild())
    shown = fields(embed)
    grants_key = next(k for k in shown if "AMP account permissions" in k)
    assert grants_key.startswith("❌") and "full admin access" in shown[grants_key]
    quick = next(v for k, v in shown.items() if k.endswith("(one button sends each to a console)"))
    assert "op Mallory" in quick and "Survival" in quick
    assert "serious" in embed.description


async def test_security_card_clean_state(h: Harness) -> None:
    h.port.grants = ["spire.*.shard.*.view"]
    embed = await security_embed(h.ctx, guild(role(OPERATOR_ROLE + 1, manage_guild=True)))
    assert embed.description == "Nothing to fix."
    assert any("Roles with Manage Server" in name for name in fields(embed))


async def test_security_card_discord_findings(h: Harness) -> None:
    h.port.grants = ["spire.*.shard.*.view"]
    risky = role(OPERATOR_ROLE, kick_members=True)
    embed = await security_embed(h.ctx, guild(risky, bot_admin=True))
    shown = fields(embed)
    assert next(k for k in shown if "Portcullis's Discord role" in k).startswith("❌")
    assert next(k for k in shown if "Operator roles with moderator powers" in k).startswith("⚠️")
    assert embed.description.endswith("at least one serious.")


async def test_security_card_reports_the_host_checks_and_lockdown(h: Harness) -> None:
    h.port.grants = ["spire.*.shard.*.view"]
    h.ctx.host_check = lambda: [Finding("run_user", BAD, "Runs as", "Portcullis is running as root."),
                                Finding("files", WARN, "File permissions", "Loose files."),
                                Finding("secrets", OK, "Secrets", "Fine.")]
    await lock(h)
    shown = fields(await security_embed(h.ctx, None))
    assert shown["❌ Runs as"] == "Portcullis is running as root."
    assert shown["⚠️ Lockdown"].startswith(f"ON by <@{OWNER}>")


async def test_security_card_survives_an_unreachable_panel(h: Harness) -> None:
    async def down() -> list[str]:
        raise ConnectionError("Cannot connect to host 10.0.0.5:8443")

    h.port.permissions = down  # type: ignore[method-assign]
    shown = fields(await security_embed(h.ctx, None))
    grants = next(v for k, v in shown.items() if "AMP account permissions" in k)
    assert grants.startswith("Couldn't read") and "ConnectionError" in grants
    text = " ".join([*fields(await security_embed(h.ctx, None)), *shown.values()])
    assert "10.0.0.5" not in text and "8443" not in text  # no address or port ever reaches Discord


@pytest.mark.parametrize("per_server", [1, 5])
async def test_security_card_stays_within_discords_limits(h: Harness, per_server: int) -> None:
    items = [{"label": f"L{k}", "command": "x" * 150} for k in range(per_server)]
    for sid in (SURVIVAL, CREATIVE):
        await h.ctx.settings.set(QUICK_KEY, items, scope=sid)
    embed = await security_embed(h.ctx, None)
    assert len(embed.fields) <= 25 and all(len(f.value) <= 1024 for f in embed.fields)
    assert len(embed) <= 6000
