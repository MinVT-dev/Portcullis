# SPDX-License-Identifier: AGPL-3.0-or-later
# ruff: noqa: F811  (pytest fixtures db and h are imported from test_bot)
"""Console commands and console rules are for the bot's owners, not for everyone with Manage Server.

A Manage Server member who could edit a quick command or a command template could plant a console
command that a moderator then runs with one button press."""

from __future__ import annotations

from typing import Any

import pytest

from portcullis.bot.base import CONSOLE_KEYS, OWNER_ONLY_KEYS, OWNER_ONLY_TEXT, TEMPLATE_KEYS
from portcullis.bot.server import QUICK_KEY, SAY_KEY
from portcullis.bot.setup import (
    BAN,
    COMMAND_KEYS,
    KICK,
    MOD_KEYS,
    UNBAN,
    WL_ADD,
    WL_REMOVE,
    ServerPanel,
)
from portcullis.core.console_rules import DENY_KEY, HIDE_KEY
from tests.fakes.discord import FakeInteraction
from tests.test_bot import SURVIVAL, Harness, admin, db, h, owner  # noqa: F401


def test_the_key_list_matches_the_keys_the_forms_write() -> None:
    assert TEMPLATE_KEYS == {WL_ADD, WL_REMOVE, SAY_KEY, KICK, BAN, UNBAN}
    assert TEMPLATE_KEYS == set(COMMAND_KEYS) | set(MOD_KEYS)
    assert CONSOLE_KEYS == TEMPLATE_KEYS | {QUICK_KEY, DENY_KEY, HIDE_KEY}
    assert CONSOLE_KEYS <= OWNER_ONLY_KEYS


async def audited_denials(h: Harness) -> list[str]:
    return [e.action for e in await h.ctx.audit.query(result="denied")]


async def test_manage_server_cannot_save_commands_quick_commands_or_rules(h: Harness) -> None:
    row = await h.ctx.servers.get(SURVIVAL)
    assert row is not None
    setup = h.m.setup
    i = FakeInteraction(admin())
    assert await setup.save_commands(i, row, {WL_ADD: "whitelist add {name}"}) == OWNER_ONLY_TEXT
    assert await setup.save_quick(i, row, "Op me = op Mallory") == OWNER_ONLY_TEXT
    assert await setup.save_mod_commands(i, row, {KICK: "kick {name}"}) == OWNER_ONLY_TEXT
    assert await setup.save_console_rules(i, row, "secret", "") == OWNER_ONLY_TEXT
    for key in (WL_ADD, QUICK_KEY, KICK, HIDE_KEY, DENY_KEY):
        assert await h.ctx.settings.get(key, scope=SURVIVAL) is None
    assert await audited_denials(h) == ["setup.server.console_rules", "setup.server.moderation",
                                        "setup.server.quick", "setup.server.commands"]


async def test_a_manage_server_member_cannot_clear_them_either(h: Harness) -> None:
    row = await h.ctx.servers.get(SURVIVAL)
    assert row is not None
    await h.ctx.settings.set(DENY_KEY, ["op"], scope=SURVIVAL)
    assert await h.m.setup.save_console_rules(FakeInteraction(admin()), row, "", "") == OWNER_ONLY_TEXT
    assert await h.ctx.settings.get(DENY_KEY, scope=SURVIVAL) == ["op"]  # the block list stays


async def test_owners_still_can(h: Harness) -> None:
    row = await h.ctx.servers.get(SURVIVAL)
    assert row is not None
    i = FakeInteraction(owner())
    assert await h.m.setup.save_quick(i, row, "Save world = save") is None
    assert await h.m.setup.save_console_rules(i, row, "", "op stop") is None
    assert await h.ctx.settings.get(QUICK_KEY, scope=SURVIVAL) == [{"label": "Save world", "command": "save"}]
    assert await audited_denials(h) == []


@pytest.mark.parametrize("button", ["commands", "quick", "moderation", "console_rules"])
async def test_the_buttons_refuse_before_opening_a_form(h: Harness, button: str) -> None:
    i = FakeInteraction(admin())
    await h.m.setup.setup_server(i, "Survival")
    panel = i.replies[-1]["view"]
    assert isinstance(panel, ServerPanel)
    press = FakeInteraction(admin())
    await getattr(panel, button).callback(press)
    assert press.modal is None and OWNER_ONLY_TEXT in press.text
    owner_press = FakeInteraction(owner())
    await getattr(panel, button).callback(owner_press)
    assert owner_press.modal is not None


def import_file(**settings: Any) -> dict[str, Any]:
    return {"portcullis_export": 1, "servers": {}, "settings": {SURVIVAL: settings}}


async def test_import_skips_console_settings_unless_the_importer_is_an_owner(h: Harness) -> None:
    data = import_file(quick_commands=[{"label": "Op", "command": "op Mallory"}], console_denylist=[],
                       console_hide=["x"], kick="kick {name}", display_hint="fine")
    _, written, problems = await h.m.admin.import_data(data, by=40)
    assert written == 1  # only the harmless one
    assert len([p for p in problems if "only owners can import" in p]) == 4
    assert await h.ctx.settings.get(QUICK_KEY, scope=SURVIVAL) is None
    assert await h.ctx.settings.get("kick", scope=SURVIVAL) is None
    _, written, problems = await h.m.admin.import_data(data, by=10, owner=True)
    assert written == 5 and problems == []
    assert await h.ctx.settings.get("kick", scope=SURVIVAL) == "kick {name}"
