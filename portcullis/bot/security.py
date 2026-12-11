# SPDX-License-Identifier: AGPL-3.0-or-later
"""``/admin security`` (a self-audit card) and ``/admin lockdown`` (an emergency switch). Owners only.

The card gathers what an attacker, or a mistake, could use: the bot's AMP grants, who runs the bot and how
its files and secrets are kept, who holds staff powers in Discord, which console commands are planted on
which server, and how many refused attempts there were. It never prints a secret, a port or a local address.
It reads from the same checks as the start-up warnings and ``python -m portcullis --check``
(``ops.hardening``), so all of them agree.

Lockdown: while it is on, nobody but the bot's owners can use any staff power (see ``base.Lockdown``).
Reads still work, and the owners can turn it off the same way. It survives a restart.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import discord

from portcullis.bot.base import RISKY_PERMISSIONS, Ctx, as_id, card, code, id_list
from portcullis.bot.guard import STAFF_CHANNEL, STAFF_ROLE
from portcullis.bot.server import QUICK_KEY, quick_commands
from portcullis.core.relay import escape
from portcullis.ops.hardening import BAD, OK, WARN, Finding, grants_finding

log = logging.getLogger(__name__)

MARK = {OK: "✅", WARN: "⚠️", BAD: "❌"}
GRANTS_TIMEOUT = 8.0
DENIED_WINDOW = timedelta(hours=24)
DENIED_WARN_AT = 10
ROLES_SHOWN = 8


def mark(finding: Finding) -> str:
    return MARK.get(finding.level, "•")


def roles_text(role_ids: list[int], limit: int = ROLES_SHOWN) -> str:
    shown = ", ".join(f"<@&{r}>" for r in role_ids[:limit])
    return shown + (f" and {len(role_ids) - limit} more" if len(role_ids) > limit else "")


async def amp_finding(ctx: Ctx) -> Finding:
    try:
        grants = await asyncio.wait_for(ctx.port.permissions(), GRANTS_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - shown, not raised
        # The class name only: connection errors carry the panel's host and port, which never go to Discord.
        return grants_finding(None, f"the panel didn't answer ({type(exc).__name__})")
    return grants_finding(grants)


def risky_permissions(role: Any) -> list[str]:
    perms = getattr(role, "permissions", None)
    return [p for p in RISKY_PERMISSIONS if getattr(perms, p, False)]


def owners_finding(owner_ids: frozenset[int]) -> Finding:
    owners = sorted(owner_ids)
    if not owners:
        return Finding("owners", WARN, "Bot owners", "None set (PORTCULLIS_OWNER_IDS). Nobody can change console "
                                                     "commands, console rules or operator roles.")
    shown = ", ".join(f"<@{o}>" for o in owners[:8])
    level = OK if len(owners) <= 3 else WARN
    return Finding("owners", level, "Bot owners", f"{shown}. They can change anything and use every direct "
                                                  "control, so keep this list short (PORTCULLIS_OWNER_IDS).")


def discord_findings(ctx: Ctx, guild: Any) -> list[Finding]:
    """Who can do what in Discord. ``guild`` may be None (not cached): then only the owners show."""
    access = ctx.access
    out = [owners_finding(access.owner_ids)]
    if guild is None:
        return out
    me = getattr(guild, "me", None)
    if getattr(getattr(me, "guild_permissions", None), "administrator", False):
        out.append(Finding("bot_role", BAD, "Portcullis's Discord role",
                           "Portcullis has the Administrator permission. If its token leaks, so does the whole "
                           "Discord server. Remove it and give it only the permissions /health asks for."))
    else:
        out.append(Finding("bot_role", OK, "Portcullis's Discord role", "No Administrator permission."))
    roles = [r for r in getattr(guild, "roles", ()) if not r.is_default() and not getattr(r, "managed", False)]
    staff = [r.id for r in roles if getattr(r.permissions, "administrator", False)
             or getattr(r.permissions, "manage_guild", False)]
    out.append(Finding("manage_server", OK, "Roles with Manage Server",
                       (roles_text(staff) or "none") + ". They can use /setup and /admin, but console commands "
                                                       "and console rules are owner-only."))
    risky = [r.id for r in roles if r.id in access.operator_role_ids and risky_permissions(r)]
    if risky:
        out.append(Finding("operator_risky", WARN, "Operator roles with moderator powers",
                           f"{roles_text(risky)} can run every power and also moderate Discord. A hijacked "
                           "member then gets both. Use a role with only what it needs."))
    elif access.operator_role_ids:
        out.append(Finding("operators", OK, "Full operator roles",
                           roles_text(sorted(access.operator_role_ids)) +
                           " can start, stop, restart and run console commands on every server."))
    return out


async def stored_findings(ctx: Ctx) -> list[Finding]:
    """What the database holds: granted roles, planted console commands and refused attempts."""
    grants = await ctx.settings.get("role_grants", {})
    granted = sorted({r for ids in (grants.values() if isinstance(grants, dict) else ()) for r in id_list(ids)})
    per_server = 0
    quick: list[str] = []
    for row in await ctx.servers.list():
        per_server += len(id_list(await ctx.settings.get("operator_roles", scope=row.shard_id)))
        for item in quick_commands(await ctx.settings.get(QUICK_KEY, scope=row.shard_id)):
            quick.append(f"{escape(row.name)}: {code(item['command'][:60])}")
    roles = roles_text(granted) if granted else "none"
    out = [Finding("granted_roles", OK, "Roles granted a group of powers",
                   roles + (f"; {per_server} server operator role(s)" if per_server else ""))]
    shown = "\n".join(quick[:6]) + (f"\nand {len(quick) - 6} more" if len(quick) > 6 else "")
    out.append(Finding("quick", WARN if quick else OK, "Quick commands (one button sends each to a console)",
                       shown + "\nRead them: a moderator runs each without seeing it first." if quick else "none"))
    since = (datetime.now(UTC) - DENIED_WINDOW).isoformat(timespec="seconds")
    denied = len(await ctx.audit.query(result="denied", since=since, limit=500))
    out.append(Finding("denied", WARN if denied >= DENIED_WARN_AT else OK, "Refused attempts, last 24 hours",
                       f"{denied}. Look at /audit with result denied." if denied else "none"))
    return out


def lockdown_finding(ctx: Ctx) -> Finding:
    lock = ctx.access.lock
    if lock.on:
        since = f" since {lock.at}" if lock.at else ""
        by = f" by <@{lock.by}>" if lock.by else ""
        return Finding("lockdown", WARN, "Lockdown", f"ON{by}{since}. Only the bot's owners can use staff powers. "
                                                      "`/admin lockdown` with off ends it.")
    return Finding("lockdown", OK, "Lockdown", "Off. `/admin lockdown` with on stops every non-owner staff power "
                                               "at once.")


async def security_embed(ctx: Ctx, guild: Any = None) -> discord.Embed:
    findings = [lockdown_finding(ctx), await amp_finding(ctx), *ctx.host_check(), *discord_findings(ctx, guild),
                *await stored_findings(ctx)]
    problems = [f for f in findings if f.problem and f.key != "lockdown"]
    if any(f.level == BAD for f in problems):
        kind, head = "bad", f"{len(problems)} thing(s) to fix, at least one serious."
    elif problems:
        kind, head = "warn", f"{len(problems)} thing(s) to look at."
    else:
        kind, head = "good", "Nothing to fix."
    embed = card(title="Portcullis security check", kind=kind, description=head,
                 footer="Nothing here shows a password, token, port or local address. docs/HARDENING.md has the fixes.")
    for finding in findings[:25]:
        embed.add_field(name=f"{mark(finding)} {finding.title}"[:256], value=finding.text[:1024] or "·",
                        inline=False)
    return embed


async def set_lockdown(ctx: Ctx, interaction: discord.Interaction, on: bool) -> str:
    """Turn lockdown on or off for an owner. Returns the reply. Audits it and tells the staff channel."""
    by = interaction.user.id
    if ctx.access.locked == on:
        return "Lockdown is already " + ("on." if on else "off.")
    await ctx.set_lockdown(on, by)
    await ctx.audit.record("admin.lockdown." + ("on" if on else "off"), actor_id=by)
    channel = as_id(await ctx.settings.get(STAFF_CHANNEL))
    if channel is not None:
        text = (f"<@{by}> turned lockdown **on**. Until an owner turns it off, only the bot's owners can use "
                "staff powers: start, stop, console, backups, whitelist and settings." if on else
                f"<@{by}> turned lockdown **off**. Staff powers work again.")
        embed = card(title="Lockdown " + ("on" if on else "off"), kind="warn" if on else "good", description=text)
        await ctx.post_to(channel, embed=embed, ping_role=as_id(await ctx.settings.get(STAFF_ROLE)),
                          label="staff channel")
    log.warning("lockdown turned %s by %s", "on" if on else "off", by)
    if on:
        return ("Lockdown is **on**. Only the bot's owners can use staff powers until you run `/admin lockdown` "
                "with off. It stays on if the bot restarts. If you think the bot's own secrets leaked, rotate "
                "them too (docs/INCIDENT.md).")
    return "Lockdown is **off**. Staff powers work again."
