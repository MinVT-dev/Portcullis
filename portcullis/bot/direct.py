# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who may use direct controls, and the bot owner's panels for them.

``allowed`` / ``require`` are what ``/server power kill`` and the backup restore and delete buttons ask.
``/admin safety`` (bot owner only) sets, per server, who else may use them and whether an update makes a
backup first. ``/admin network`` (bot owner only) sets what the network features show. The owner's id comes
from ``PORTCULLIS_OWNER_IDS``: nothing in Discord (roles, Manage Server, being the server's owner) makes
someone the bot owner.
"""

from __future__ import annotations

import logging
from typing import Any

import discord
from discord import app_commands

from portcullis.bot.base import Ctx, Module, OwnedView, card, reply
from portcullis.core.direct import (
    BACKUP_FIRST_KEY,
    GRANT_LIMIT,
    GRANTS_KEY,
    Grants,
    clamp,
    is_amp_own,
    may_use,
    parse_grants,
)
from portcullis.db.repos import ServerRow

log = logging.getLogger(__name__)

SHOW_HOST_KEY = "network_show_host"  # bot scope, default False: put the public host on status cards
NET_ALERTS_KEY = "network_alerts"  # bot scope, default True: alert when a route is down


def own_instance(row: ServerRow) -> bool:
    return is_amp_own(row.template, row.amp_name) or is_amp_own(None, row.display_name)


async def grants_for(ctx: Ctx, shard_id: str) -> Grants:
    return parse_grants(await ctx.settings.get(GRANTS_KEY, scope=shard_id))


def locked(ctx: Ctx, user: Any) -> bool:
    """True while a lockdown (the security module) is on. Absent before that module exists."""
    check = getattr(ctx, "lockdown_blocks", None)
    return bool(check(user)) if callable(check) else False


async def allowed(ctx: Ctx, user: Any, row: ServerRow) -> bool:
    return may_use(owner=ctx.access.is_owner(user), user_id=user.id,
                   role_ids={r.id for r in getattr(user, "roles", ())}, grants=await grants_for(ctx, row.shard_id),
                   own_instance=own_instance(row), locked=locked(ctx, user))


async def require(ctx: Ctx, interaction: discord.Interaction, row: ServerRow, node: str) -> bool:
    """Check a direct control, audit and answer a refusal. The audit entry makes staff hear about it."""
    if await allowed(ctx, interaction.user, row):
        return True
    await ctx.audit.record(node, actor_id=interaction.user.id, shard_id=row.shard_id, result="denied")
    if own_instance(row):
        text = "Direct controls are never available for AMP's own instance."
    else:
        text = ("That is a direct control: only the bot owner can use it, unless the owner allowed you for this "
                "server.")
    await reply(interaction, text)
    return False


async def backup_first(ctx: Ctx, shard_id: str) -> bool:
    return bool(await ctx.settings.get(BACKUP_FIRST_KEY, False, scope=shard_id))


# --------------------------------------------------------------------------- the owner's panels


class SafetyView(OwnedView):
    """Per server: who else may use direct controls, and the backup before an update."""

    def __init__(self, ctx: Ctx, row: ServerRow, grants: Grants, backup_on: bool, owner_id: int) -> None:
        super().__init__(owner_id, timeout=300)
        self.ctx, self.row = ctx, row
        users: discord.ui.UserSelect[SafetyView] = discord.ui.UserSelect(
            placeholder="People who may use direct controls here", min_values=0, max_values=GRANT_LIMIT,
            default_values=[discord.Object(id=i, type=discord.User) for i in sorted(grants.users)][:GRANT_LIMIT],
            row=0)
        users.callback = self._users  # type: ignore[method-assign]
        roles: discord.ui.RoleSelect[SafetyView] = discord.ui.RoleSelect(
            placeholder="Roles that may use direct controls here", min_values=0, max_values=GRANT_LIMIT,
            default_values=[discord.Object(id=i, type=discord.Role) for i in sorted(grants.roles)][:GRANT_LIMIT],
            row=1)
        roles.callback = self._roles  # type: ignore[method-assign]
        self.users_select, self.roles_select = users, roles
        self.grants = grants
        if not own_instance(row):  # AMP's own instance can't be given away, so it gets no selects
            self.add_item(users)
            self.add_item(roles)
        self.toggle: discord.ui.Button[SafetyView] = discord.ui.Button(row=2)
        self.toggle.callback = self._toggle  # type: ignore[method-assign]
        self.backup_on = backup_on
        self._label()
        self.add_item(self.toggle)

    def _label(self) -> None:
        self.toggle.label = f"Back up before updating: {'on' if self.backup_on else 'off'}"
        self.toggle.style = discord.ButtonStyle.success if self.backup_on else discord.ButtonStyle.secondary

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not self.ctx.access.is_owner(interaction.user):  # the owner list is checked again on every press
            await reply(interaction, "Only the bot owner can change this.")
            return False
        return await super().interaction_check(interaction)

    async def _save(self, interaction: discord.Interaction, grants: Grants) -> None:
        if own_instance(self.row):
            await reply(interaction, "Direct controls can't be given for AMP's own instance.")
            return
        self.grants = grants
        await self.ctx.settings.set(GRANTS_KEY, grants.to_json(), scope=self.row.shard_id, by=interaction.user.id)
        await self.ctx.audit.record("admin.direct.grants", actor_id=interaction.user.id, shard_id=self.row.shard_id,
                                    detail=grants.to_json())
        await interaction.response.edit_message(embed=safety_embed(self.row, grants, self.backup_on), view=self)

    async def _users(self, interaction: discord.Interaction) -> None:
        picked = {u.id for u in self.users_select.values if not getattr(u, "bot", False)}
        await self._save(interaction, Grants(users=clamp(picked), roles=self.grants.roles))

    async def _roles(self, interaction: discord.Interaction) -> None:
        roles = {r.id for r in self.roles_select.values if not r.is_default() and not r.managed}
        await self._save(interaction, Grants(users=self.grants.users, roles=clamp(roles)))

    async def _toggle(self, interaction: discord.Interaction) -> None:
        self.backup_on = not self.backup_on
        await self.ctx.settings.set(BACKUP_FIRST_KEY, self.backup_on, scope=self.row.shard_id, by=interaction.user.id)
        await self.ctx.audit.record("admin.backup_before_update", actor_id=interaction.user.id,
                                    shard_id=self.row.shard_id, detail={"on": self.backup_on})
        self._label()
        await interaction.response.edit_message(embed=safety_embed(self.row, self.grants, self.backup_on), view=self)


def safety_embed(row: ServerRow, grants: Grants, backup_on: bool) -> discord.Embed:
    embed = card(title=f"Direct control: {row.name}"[:256], kind="warn" if grants.users or grants.roles else "info")
    embed.description = ("Force kill, restoring a backup and deleting a backup. The bot owner can always use them. "
                         "Anyone below can use them on this server only.")
    if own_instance(row):
        embed.add_field(name="AMP's own instance", value="Direct controls can't be given for this one. "
                        "Only the bot owner can use them.", inline=False)
    else:
        people = " ".join(f"<@{i}>" for i in sorted(grants.users)) or "nobody"
        roles = " ".join(f"<@&{i}>" for i in sorted(grants.roles)) or "no roles"
        embed.add_field(name="People", value=people, inline=False)
        embed.add_field(name="Roles", value=roles, inline=False)
    embed.add_field(name="Back up before updating", value="On" if backup_on else "Off", inline=False)
    embed.set_footer(text="Only you can see and change this.")
    return embed


class NetworkView(OwnedView):
    """Bot-wide switches for the network features. The public host is the only address ever shown."""

    def __init__(self, ctx: Ctx, show_host: bool, alerts_on: bool, owner_id: int) -> None:
        super().__init__(owner_id, timeout=300)
        self.ctx, self.show_host, self.alerts_on = ctx, show_host, alerts_on
        self.host_button: discord.ui.Button[NetworkView] = discord.ui.Button(row=0)
        self.host_button.callback = self._host  # type: ignore[method-assign]
        self.alert_button: discord.ui.Button[NetworkView] = discord.ui.Button(row=0)
        self.alert_button.callback = self._alerts  # type: ignore[method-assign]
        self._labels()
        self.add_item(self.host_button)
        self.add_item(self.alert_button)

    def _labels(self) -> None:
        self.host_button.label = f"Show the public host on status cards: {'on' if self.show_host else 'off'}"
        self.host_button.style = discord.ButtonStyle.success if self.show_host else discord.ButtonStyle.secondary
        self.alert_button.label = f"Route alerts: {'on' if self.alerts_on else 'off'}"
        self.alert_button.style = discord.ButtonStyle.success if self.alerts_on else discord.ButtonStyle.secondary

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not self.ctx.access.is_owner(interaction.user):
            await reply(interaction, "Only the bot owner can change this.")
            return False
        return await super().interaction_check(interaction)

    async def _flip(self, interaction: discord.Interaction, key: str, value: bool) -> None:
        await self.ctx.settings.set(key, value, by=interaction.user.id)
        await self.ctx.audit.record(f"admin.{key}", actor_id=interaction.user.id, detail={"on": value})
        self._labels()
        await interaction.response.edit_message(embed=network_embed(self.show_host, self.alerts_on), view=self)

    async def _host(self, interaction: discord.Interaction) -> None:
        self.show_host = not self.show_host
        await self._flip(interaction, SHOW_HOST_KEY, self.show_host)

    async def _alerts(self, interaction: discord.Interaction) -> None:
        self.alerts_on = not self.alerts_on
        await self._flip(interaction, NET_ALERTS_KEY, self.alerts_on)


def network_embed(show_host: bool, alerts_on: bool) -> discord.Embed:
    embed = card(title="Network features", kind="info")
    embed.description = ("Portcullis reads AMP's Networking tab. It never shows a port or a private address. "
                         "The only address it can show is the **Public host / IP** saved on the spire "
                         "(Spire > Settings > Networking).")
    embed.add_field(name="Public host on status cards", value="Shown" if show_host else "Hidden", inline=True)
    embed.add_field(name="Route alerts", value="On" if alerts_on else "Off", inline=True)
    embed.set_footer(text="Only you can see and change this.")
    return embed


class DirectModule(Module):
    """``/admin safety`` and ``/admin network``, added to the ``/admin`` group (so it registers after it)."""

    async def owner_only(self, interaction: discord.Interaction) -> bool:
        if not await self.in_guild(interaction):
            return False
        if self.ctx.access.is_owner(interaction.user):
            return True
        await self.ctx.audit.record("admin.owner_panel", actor_id=interaction.user.id, result="denied")
        await reply(interaction, "Only the bot owner can open this.")
        return False

    async def safety(self, interaction: discord.Interaction, server: str) -> None:
        if not await self.owner_only(interaction):
            return
        row = await self.server(interaction, server)
        if row is None:
            return
        grants = await grants_for(self.ctx, row.shard_id)
        on = await backup_first(self.ctx, row.shard_id)
        await reply(interaction, embed=safety_embed(row, grants, on),
                    view=SafetyView(self.ctx, row, grants, on, interaction.user.id))

    async def network(self, interaction: discord.Interaction) -> None:
        if not await self.owner_only(interaction):
            return
        show = bool(await self.ctx.settings.get(SHOW_HOST_KEY, False))
        alerts_on = bool(await self.ctx.settings.get(NET_ALERTS_KEY, True))
        await reply(interaction, embed=network_embed(show, alerts_on),
                    view=NetworkView(self.ctx, show, alerts_on, interaction.user.id))

    def register(self, tree: app_commands.CommandTree) -> None:
        group = tree.get_command("admin")
        if not isinstance(group, app_commands.Group):  # pragma: no cover - the admin module registers first
            raise RuntimeError("DirectModule must register after AdminModule")

        @group.command(name="safety", description="Who may kill or restore a server, and backups before updates "
                                                  "(bot owner)")
        @app_commands.describe(server="The game server")
        @app_commands.autocomplete(server=self.autocomplete_server)
        async def safety(interaction: discord.Interaction, server: str) -> None:
            await self.safety(interaction, server)

        @group.command(name="network", description="What the network features show (bot owner)")
        async def network(interaction: discord.Interaction) -> None:
            await self.network(interaction)

