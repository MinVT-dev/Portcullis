# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Acknowledge button under crash and offline alerts, and what an acknowledgement silences.

Kept apart from ``alerting`` (which uses ``acknowledged`` and ``ack_view``) and ``maintenance`` (which
handles the press) so neither imports the other.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import discord

from portcullis.bot.base import Ctx, as_id

if TYPE_CHECKING:
    from portcullis.bot.maintenance import MaintenanceModule

ACK_KEY = "alert_ack"  # server scope: {"by": id, "until": iso}
ACK_FAMILY = ("crash", "offline", "crash_loop")  # what an acknowledgement silences
ACK_KINDS = ("crash", "offline")  # alerts that get the button
ACK_FOR = timedelta(hours=6)


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


async def acknowledged(ctx: Ctx, shard_id: str, kind: str, now: datetime | None = None) -> int | None:
    """Who acknowledged this server's outage, while it still counts. None for other kinds or none."""
    if kind not in ACK_FAMILY:
        return None
    value = await ctx.settings.get(ACK_KEY, scope=shard_id)
    if not isinstance(value, dict):
        return None
    until = _time(value.get("until"))
    if until is None or until <= (now or datetime.now(UTC)):
        return None
    return as_id(value.get("by"))


async def clear_ack(ctx: Ctx, shard_id: str) -> None:
    await ctx.settings.delete(ACK_KEY, scope=shard_id)


class AckButton(discord.ui.DynamicItem[discord.ui.Button[Any]],
                template=r"ack:(?P<kind>[a-z_]+):(?P<server>[0-9a-fA-F-]{8,40})"):
    """Works across bot restarts: the kind and server are in the custom id."""

    module: MaintenanceModule | None = None

    def __init__(self, kind: str, server: str) -> None:
        super().__init__(discord.ui.Button(label="Acknowledge", style=discord.ButtonStyle.secondary,
                                           emoji="✅", custom_id=f"ack:{kind}:{server}"))
        self.kind, self.server = kind, server

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Item[Any],
                             match: re.Match[str]) -> AckButton:
        return cls(match["kind"], match["server"])

    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        assert self.module is not None
        return await self.module.in_guild(interaction)

    async def callback(self, interaction: discord.Interaction) -> None:
        assert self.module is not None
        await self.module.acknowledge(interaction, self.kind, self.server)


def ack_view(kind: str, server: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(AckButton(kind, server))
    return view
