# SPDX-License-Identifier: AGPL-3.0-or-later
"""Maintenance mode, and the Acknowledge button on crash and offline alerts.

``/monitor maintenance`` mutes a server's alerts for a set time with a reason, and the status card says so
("Maintenance until 22:00: moving the world"), so the quiet isn't mistaken for a healthy server. It uses the
same mute as ``/monitor mute``; ending it lifts the mute.

**Acknowledge** sits under an alert for a server that went offline or crashed. Pressing it records who is on
it, replaces the button with their name, and stops the repeat alerts of that family for that server until it
recovers (or six hours pass). It silences nothing about other servers or other kinds of alert.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import discord
from discord import app_commands

from portcullis.bot.ack import ACK_FOR, ACK_KEY, AckButton
from portcullis.bot.alerting import AlertRouter, parse_time
from portcullis.bot.base import NONE, Ctx, Module, reply, valid_line
from portcullis.core.relay import escape

log = logging.getLogger(__name__)

MAINT_KEY = "maintenance"  # server scope: {"until": iso, "reason": str, "by": id}
REASON_MAX = 100
MAX_MINUTES = 10080


async def maintenance_for(ctx: Ctx, shard_id: str, now: datetime | None = None) -> tuple[datetime, str | None] | None:
    """(until, reason) while the server is in maintenance."""
    value = await ctx.settings.get(MAINT_KEY, scope=shard_id)
    if not isinstance(value, dict):
        return None
    until = parse_time(value.get("until"))
    if until is None or until <= (now or datetime.now(UTC)):
        return None
    reason = value.get("reason")
    return until, reason if isinstance(reason, str) and reason else None


def maintenance_line(info: tuple[datetime, str | None]) -> str:
    until, reason = info
    text = f"🛠 Maintenance until {discord.utils.format_dt(until, 't')}"
    return f"{text}: {escape(reason)}" if reason else text


class MaintenanceModule(Module):
    def __init__(self, ctx: Ctx, router: AlertRouter) -> None:
        super().__init__(ctx)
        self.router = router
        AckButton.module = self

    async def acknowledge(self, interaction: discord.Interaction, kind: str, server: str) -> None:
        row = await self.ctx.servers.get(server)
        if row is None:
            await reply(interaction, "I don't know that server any more.")
            return
        if not await self.require_mod(interaction, "monitor.ack", row.shard_id):
            return
        until = datetime.now(UTC) + ACK_FOR
        await self.ctx.settings.set(ACK_KEY, {"by": interaction.user.id, "until": until.isoformat(timespec="seconds")},
                                    scope=row.shard_id, by=interaction.user.id)
        await self.ctx.audit.record("monitor.ack", actor_id=interaction.user.id, shard_id=row.shard_id, target=kind)
        message = interaction.message
        text = (message.content if message is not None else "") or ""
        done = (f"{text}\n✅ {interaction.user.mention} is on it. Repeat alerts for this server are paused "
                "until it recovers.")
        await interaction.response.edit_message(content=done[:2000], view=None, allowed_mentions=NONE)

    async def maintenance(self, interaction: discord.Interaction, server: str, minutes: int,
                          reason: str | None = None) -> None:
        if not await self.in_guild(interaction):
            return
        row = await self.server(interaction, server)
        if row is None or not await self.require_mod(interaction, "monitor.mute", row.shard_id):
            return
        if not 0 <= minutes <= MAX_MINUTES:
            await reply(interaction, "Minutes go from 0 (end maintenance) to 10080 (a week).")
            return
        if reason is not None and (len(reason) > REASON_MAX or not valid_line(reason)):
            await reply(interaction, f"Keep the reason to one line of up to {REASON_MAX} characters.")
            return
        name = escape(row.name)
        if minutes == 0:
            await self.ctx.settings.delete(MAINT_KEY, scope=row.shard_id)
            await self.router.mute(row.shard_id, 0, by=interaction.user.id)
            await self.ctx.audit.record("monitor.maintenance", actor_id=interaction.user.id, shard_id=row.shard_id,
                                        target="end")
            await reply(interaction, f"**{name}** is out of maintenance. Its alerts are on again.")
            return
        until = await self.router.mute(row.shard_id, minutes, by=interaction.user.id)
        assert until is not None
        await self.ctx.settings.set(MAINT_KEY, {"until": until.isoformat(timespec="seconds"),
                                                "reason": reason or "", "by": interaction.user.id},
                                    scope=row.shard_id, by=interaction.user.id)
        await self.ctx.audit.record("monitor.maintenance", actor_id=interaction.user.id, shard_id=row.shard_id,
                                    target=str(minutes), detail={"reason": reason} if reason else None)
        await reply(interaction, f"**{name}** is in maintenance until <t:{int(until.timestamp())}:f>. Its alerts are "
                                 "muted and its status says so. `/monitor maintenance minutes:0` ends it.")

    def register(self, tree: app_commands.CommandTree) -> None:
        group = tree.get_command("monitor")
        if not isinstance(group, app_commands.Group):  # pragma: no cover - the monitor module registers first
            raise RuntimeError("MaintenanceModule must register after Monitor")

        @group.command(name="maintenance",
                       description="Mute a server's alerts and mark it as in maintenance (operators)")
        @app_commands.describe(server="The game server", minutes=f"How long, 1 to {MAX_MINUTES} (0 ends it)",
                               reason="Shown on its status (optional)")
        @app_commands.autocomplete(server=self.autocomplete_server)
        async def maintenance(interaction: discord.Interaction, server: str, minutes: int,
                              reason: str | None = None) -> None:
            await self.maintenance(interaction, server, minutes, reason)
