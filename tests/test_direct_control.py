# SPDX-License-Identifier: AGPL-3.0-or-later
# ruff: noqa: F811  (pytest fixtures db and h are imported from test_bot)
"""Direct control (Min, 2026-12-11): force kill, backup restore/delete, grants, backup before an update,
maintenance with Acknowledge, the shared ban list."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from portcullis.bot import direct
from portcullis.bot.ack import ACK_KEY, acknowledged, clear_ack
from portcullis.bot.alerting import Alert, AlertRouter
from portcullis.bot.bans import SharedBans
from portcullis.bot.server import KillConfirm
from portcullis.core.direct import (
    BACKUP_FIRST_KEY,
    GRANTS_KEY,
    Grants,
    clamp,
    is_amp_own,
    may_use,
    parse_grants,
)
from portcullis.core.types import Backup, Player, PlayerJoined, PowerAction, ServerId, ServerState
from portcullis.db.bans import LIMIT, SharedBanRepo
from tests.fakes.discord import FakeInteraction, FakeMember, FakeRole
from tests.test_bot import (  # noqa: F401
    CREATIVE,
    OPERATOR_ROLE,
    OWNER,
    SURVIVAL,
    Harness,
    admin,
    db,
    h,
    member,
    operator,
    owner,
)
from tests.test_monitoring import channels

NOW = datetime.now(UTC)


# ------------------------------------------------------------------ the pure rule


def test_may_use_owner_always_everyone_else_only_when_granted() -> None:
    none = Grants()
    grants = Grants(users=frozenset({7}), roles=frozenset({9}))
    base: dict[str, Any] = {"user_id": 7, "role_ids": [], "own_instance": False}
    assert may_use(owner=True, grants=none, **base)
    assert not may_use(owner=False, grants=none, **base)
    assert may_use(owner=False, grants=grants, **base)
    assert may_use(owner=False, grants=grants, **{**base, "user_id": 8, "role_ids": [9]})
    assert not may_use(owner=False, grants=grants, **{**base, "user_id": 8, "role_ids": [10]})


def test_own_instance_and_lockdown_block_everyone_but_the_owner_for_own_instance() -> None:
    grants = Grants(users=frozenset({7}))
    base: dict[str, Any] = {"user_id": 7, "role_ids": []}
    assert not may_use(owner=False, grants=grants, own_instance=True, **base)  # a stored grant is ignored
    assert not may_use(owner=False, grants=grants, own_instance=False, locked=True, **base)
    assert may_use(owner=True, grants=grants, own_instance=False, locked=True, **base)


def test_parse_grants_survives_junk() -> None:
    assert parse_grants(None) == Grants() and parse_grants("x") == Grants() and parse_grants([1]) == Grants()
    got = parse_grants({"users": [1, "2", True, -3, 4], "roles": "no"})
    assert got.users == {1, 4} and got.roles == frozenset()
    assert parse_grants(got.to_json()) == got
    assert len(clamp(range(1, 50))) == 10


@pytest.mark.parametrize(("template", "name", "own"), [
    ("ADS", None, True), ("amp-core", None, True), ("minecraft", "AMP", True), ("unturned", "Survival", False),
    (None, None, False), ("minecraft", "Amp Fans", False),
])
def test_is_amp_own(template: str | None, name: str | None, own: bool) -> None:
    assert is_amp_own(template, name) is own


# ------------------------------------------------------------------ force kill


async def kill_prompt(h: Harness, user: FakeMember) -> FakeInteraction:
    row = await h.ctx.servers.find("Survival")
    assert row is not None
    i = FakeInteraction(user)
    await h.m.server.force_kill(i, row)  # type: ignore[arg-type]
    return i


async def kill_submit(h: Harness, user: FakeMember, typed: str) -> FakeInteraction:
    prompt = await kill_prompt(h, user)
    modal = prompt.modal
    assert isinstance(modal, KillConfirm)
    modal.typed._value = typed
    submit = FakeInteraction(user)
    await modal.on_submit(submit)  # type: ignore[arg-type]
    return submit


@pytest.mark.parametrize("who", [member, operator, admin])
async def test_kill_is_refused_for_everyone_but_the_bot_owner(h: Harness, who: Any) -> None:
    i = await kill_prompt(h, who())
    assert i.modal is None and "direct control" in i.text
    assert h.port.power_calls == []
    assert [e.result for e in await h.ctx.audit.query(action_prefix="server.power.kill")] == ["denied"]


async def test_kill_owner_types_the_name_and_it_is_audited(h: Harness) -> None:
    done = await kill_submit(h, owner(), "survival")
    assert h.port.power_calls == [(ServerId(SURVIVAL), PowerAction.KILL)]
    assert "Force killed **Survival**" in done.text and done.replies[-1].get("ephemeral") is False
    assert h.ctx.offline_expected(SURVIVAL)
    assert [e.result for e in await h.ctx.audit.query(action_prefix="server.power.kill")] == ["ok"]


async def test_kill_is_never_part_of_power_all(h: Harness) -> None:
    i = FakeInteraction(owner())
    await h.m.server.power_all(i, "kill")  # type: ignore[arg-type]
    assert h.port.power_calls == [] and "Choose start, stop or restart" in i.text


async def test_kill_with_the_wrong_name_kills_nothing(h: Harness) -> None:
    done = await kill_submit(h, owner(), "Creative")
    assert h.port.power_calls == [] and "nothing was killed" in done.text


async def test_kill_on_an_old_amp_says_so(h: Harness) -> None:
    h.port.kill_unsupported = True
    done = await kill_submit(h, owner(), "Survival")
    assert "AMP" in done.text and "Couldn't kill" in done.text
    assert [e.result for e in await h.ctx.audit.query(action_prefix="server.power.kill")] == ["failed"]


async def test_kill_of_an_offline_server_is_skipped(h: Harness) -> None:
    h.port._set_state(ServerId(SURVIVAL), ServerState.STOPPED)
    i = await kill_prompt(h, owner())
    assert i.modal is None and "already offline" in i.text


async def test_a_granted_user_can_kill_that_one_server_only(h: Harness) -> None:
    await h.ctx.settings.set(GRANTS_KEY, {"users": [20], "roles": []}, scope=SURVIVAL)
    assert (await kill_prompt(h, member(20))).modal is not None
    other = await h.ctx.servers.find("Creative")
    assert other is not None and not await direct.allowed(h.ctx, member(20), other)
    assert await direct.allowed(h.ctx, FakeMember(21, roles=[FakeRole(5)]), other) is False


async def test_a_granted_role_works_and_a_lockdown_pauses_it(h: Harness) -> None:
    await h.ctx.settings.set(GRANTS_KEY, {"users": [], "roles": [5]}, scope=SURVIVAL)
    row = await h.ctx.servers.find("Survival")
    assert row is not None
    holder = FakeMember(33, roles=[FakeRole(5)])
    assert await direct.allowed(h.ctx, holder, row)
    h.ctx.lockdown_blocks = lambda user: True  # type: ignore[attr-defined]
    assert not await direct.allowed(h.ctx, holder, row)
    assert await direct.allowed(h.ctx, owner(), row)  # the owner is never locked out


async def test_nobody_gets_a_direct_control_on_amps_own_instance(h: Harness) -> None:
    h.port.add_server("d" * 32, "AMP", template="ads")
    await h.ctx.servers.sync(await h.port.list_servers())
    row = await h.ctx.servers.find("AMP")
    assert row is not None
    await h.ctx.settings.set(GRANTS_KEY, {"users": [20], "roles": []}, scope=row.shard_id)  # a stored grant
    assert not await direct.allowed(h.ctx, member(20), row)
    i = FakeInteraction(member(20))
    assert not await direct.require(h.ctx, i, row, "server.power.kill")  # type: ignore[arg-type]
    assert "AMP's own instance" in i.text


# ------------------------------------------------------------------ backup before an update


@pytest.fixture
async def bh(h: Harness) -> Harness:
    h.port.servers[ServerId(SURVIVAL)].backups = [Backup("b0", "Nightly", NOW - timedelta(days=1))]

    async def no_wait(seconds: float) -> None:
        return None

    h.m.server.sleep = no_wait
    return h


async def update(h: Harness) -> FakeInteraction:
    row = await h.ctx.servers.find("Survival")
    assert row is not None
    i = FakeInteraction(owner())
    await h.m.server.do_power(i, row, PowerAction.UPDATE, confirmed=True)  # type: ignore[arg-type]
    return i


async def test_update_does_not_back_up_unless_asked(bh: Harness) -> None:
    await update(bh)
    assert bh.port.backup_calls == []
    assert (ServerId(SURVIVAL), PowerAction.UPDATE) in bh.port.power_calls


async def test_update_backs_up_first_when_on(bh: Harness) -> None:
    await bh.ctx.settings.set(BACKUP_FIRST_KEY, True, scope=SURVIVAL)
    done = await update(bh)
    assert [c[0] for c in bh.port.backup_calls] == ["create"]
    assert (ServerId(SURVIVAL), PowerAction.UPDATE) in bh.port.power_calls
    assert "backup of **Survival** first" in done.text
    assert await bh.ctx.audit.query(action_prefix="backup.create")


async def test_update_stops_when_the_backup_cannot_be_made(h: Harness) -> None:
    await h.ctx.settings.set(BACKUP_FIRST_KEY, True, scope=SURVIVAL)  # the fake refuses with no earlier backup
    done = await update(h)
    assert h.port.power_calls == [] and "wasn't started" in done.text
    assert [e.result for e in await h.ctx.audit.query(action_prefix="server.power.update")] == ["failed"]


async def test_update_stops_when_the_backup_never_finishes(bh: Harness) -> None:
    await bh.ctx.settings.set(BACKUP_FIRST_KEY, True, scope=SURVIVAL)
    real = bh.port.create_backup

    async def stuck(server: ServerId, name: str) -> None:
        await real(server, name)
        bh.port.servers[server].backups[-1] = Backup("new", name, NOW, status="Running")

    bh.port.create_backup = stuck  # type: ignore[method-assign]
    done = await update(bh)
    assert (ServerId(SURVIVAL), PowerAction.UPDATE) not in bh.port.power_calls
    assert "wasn't finished" in done.text


# ------------------------------------------------------------------ Acknowledge


async def test_acknowledge_pauses_the_outage_alerts_until_recovery(h: Harness) -> None:
    sent = channels(h, 600)
    await h.ctx.settings.set("alert_channel", 600)
    router = AlertRouter(h.ctx)
    await h.ctx.settings.set(ACK_KEY, {"by": 20, "until": (NOW + timedelta(hours=1)).isoformat()}, scope=SURVIVAL)
    assert await acknowledged(h.ctx, SURVIVAL, "crash") == 20
    assert await acknowledged(h.ctx, SURVIVAL, "offline") == 20
    assert await acknowledged(h.ctx, SURVIVAL, "update") is None  # other alert kinds still come through
    assert await router.send(Alert(kind="offline", text="down", server=SURVIVAL)) is False
    assert sent[600].sent == []
    assert await router.send(Alert(kind="recovered", text="🟢 back", server=SURVIVAL, ping=False))
    assert await acknowledged(h.ctx, SURVIVAL, "crash") is None  # recovery cleared it


async def test_an_old_acknowledgement_counts_for_nothing(h: Harness) -> None:
    await h.ctx.settings.set(ACK_KEY, {"by": 20, "until": (NOW - timedelta(minutes=1)).isoformat()}, scope=SURVIVAL)
    assert await acknowledged(h.ctx, SURVIVAL, "crash") is None
    await h.ctx.settings.set(ACK_KEY, "garbage", scope=SURVIVAL)
    assert await acknowledged(h.ctx, SURVIVAL, "crash") is None
    await clear_ack(h.ctx, SURVIVAL)


async def test_the_acknowledge_button_needs_a_moderator(h: Harness) -> None:
    i = FakeInteraction(member())
    await h.m.maintenance.acknowledge(i, "crash", SURVIVAL)  # type: ignore[arg-type]
    assert await acknowledged(h.ctx, SURVIVAL, "crash") is None
    ok = FakeInteraction(operator())
    ok.message = None  # type: ignore[attr-defined]
    await h.m.maintenance.acknowledge(ok, "crash", SURVIVAL)  # type: ignore[arg-type]
    assert await acknowledged(h.ctx, SURVIVAL, "crash") == 30
    assert sorted(e.result for e in await h.ctx.audit.query(action_prefix="monitor.ack")) == ["denied", "ok"]


async def test_maintenance_mutes_alerts_and_zero_ends_it(h: Harness) -> None:
    await h.m.maintenance.maintenance(FakeInteraction(operator()), "Survival", 30, "mod update")  # type: ignore[arg-type]
    router = h.m.maintenance.router
    assert await router.muted_until(SURVIVAL) is not None
    await h.m.maintenance.maintenance(FakeInteraction(operator()), "Survival", 0)  # type: ignore[arg-type]
    assert await router.muted_until(SURVIVAL) is None
    nope = FakeInteraction(member())
    await h.m.maintenance.maintenance(nope, "Survival", 30)  # type: ignore[arg-type]
    assert await router.muted_until(SURVIVAL) is None


# ------------------------------------------------------------------ the shared ban list


async def test_shared_ban_repo(db: Any) -> None:
    repo = SharedBanRepo(db)
    assert await repo.add("unturned", "Bob", "cheating", 1) is True
    assert await repo.add("unturned", "Bob", None, 2) is False
    assert (await repo.get("unturned", "Bob")).reason == "cheating"  # type: ignore[union-attr]
    assert await repo.get("minecraft", "Bob") is None  # per game
    assert await repo.remove("unturned", "Bob") and not await repo.remove("unturned", "Bob")
    for n in range(LIMIT):
        assert await repo.add("g", f"p{n}", None, None) is True
    assert await repo.add("g", "one more", None, None) is None


async def shared(h: Harness) -> tuple[SharedBans, Any]:
    h.port.add_server("e" * 32, "Survival 2", template="unturned")
    await h.ctx.servers.sync(await h.port.list_servers())
    for sid in (SURVIVAL, "e" * 32):
        await h.ctx.settings.set("ban", "ban {name} {reason}", scope=sid)
        await h.ctx.settings.set("unban", "unban {name}", scope=sid)
    row = await h.ctx.servers.find("Survival")
    return SharedBans(h.ctx), row


async def test_shared_ban_reaches_every_server_of_the_game_only(h: Harness) -> None:
    bans, row = await shared(h)
    reach = await bans.reach(row, "ban")
    assert sorted(r.name for r, _ in reach) == ["Survival", "Survival 2"]  # Creative is another game
    i = FakeInteraction(owner())
    await bans.apply(i, row, "Bob", "ban", "cheating")  # type: ignore[arg-type]
    assert sorted(line for _, line in h.port.sent) == ["ban Bob cheating", "ban Bob cheating"]
    assert await bans.repo.get("unturned", "Bob") is not None
    assert "Banned **Bob** on 2 servers" in i.text
    audit = await h.ctx.audit.query(action_prefix="player.moderate.ban.shared")
    assert audit[0].detail["servers"] == 2
    await bans.apply(FakeInteraction(owner()), row, "Bob", "unban", None)  # type: ignore[arg-type]
    assert await bans.repo.get("unturned", "Bob") is None and h.port.sent[-1][1] == "unban Bob"


async def test_shared_ban_keeps_going_when_one_server_fails(h: Harness) -> None:
    bans, row = await shared(h)
    real = h.port.send_console

    async def flaky(server: ServerId, line: str) -> None:
        if server == ServerId("e" * 32):
            raise RuntimeError("offline")
        await real(server, line)

    h.port.send_console = flaky  # type: ignore[method-assign]
    i = FakeInteraction(owner())
    await bans.apply(i, row, "Bob", "ban", None)  # type: ignore[arg-type]
    assert "Banned **Bob** on 1 server." in i.text and "Survival 2" in i.text
    assert await bans.repo.get("unturned", "Bob") is not None  # still on the list: enforced when they join


async def test_a_listed_name_is_banned_when_it_joins_and_not_every_second(h: Harness) -> None:
    bans, row = await shared(h)
    clock = [0.0]
    bans.clock = lambda: clock[0]
    await bans.repo.add("unturned", "Bob", "cheating", 1)
    event = PlayerJoined(server=ServerId("e" * 32), at=NOW, player=Player("Bob"))
    await bans(event)
    await bans(event)  # a second join inside the gap is ignored
    assert h.port.sent == [(ServerId("e" * 32), "ban Bob cheating")]
    clock[0] = 120
    await bans(event)
    assert len(h.port.sent) == 2
    await bans(PlayerJoined(server=ServerId("e" * 32), at=NOW, player=Player("Alice")))  # not listed
    assert len(h.port.sent) == 2
    await bans(PlayerJoined(server=ServerId(CREATIVE), at=NOW, player=Player("Bob")))  # another game
    assert len(h.port.sent) == 2


async def test_shared_ban_without_a_game_or_command_says_so(h: Harness) -> None:
    bans = SharedBans(h.ctx)
    row = await h.ctx.servers.find("Survival")
    assert row is not None
    i = FakeInteraction(owner())
    assert await bans.ask(i, row, "Bob", "ban", None, lambda _i: None) is False  # type: ignore[arg-type]
    assert "No server of this game has a ban command" in i.text
