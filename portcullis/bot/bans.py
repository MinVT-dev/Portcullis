# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared ban list: one ban for every server of the same game.

``/player moderate action:ban scope:every server of this game`` asks first (it names every server it reaches),
then stores the name against the game (the AMP template) and sends each server's own ban command. The stored
name is also enforced when someone joins a server of that game, so servers that were offline at the time, and
servers added later, catch up. ``unban`` with the same scope removes the name and sends each unban command.

It sends only the ban, kick and unban templates an admin already set under ``/setup server``, so it can
do nothing a moderator couldn't do one server at a time. Every step is in the audit log.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable

import discord

from portcullis.bot.base import MOD_CHANNEL, Ctx, fill, reply, short_error, thinking
from portcullis.bot.errors import plain_error
from portcullis.bot.guard import Confirm
from portcullis.core.relay import escape
from portcullis.core.types import PlayerJoined, ServerEvent
from portcullis.db.bans import SharedBanRepo
from portcullis.db.repos import ServerRow

log = logging.getLogger(__name__)

SCOPE_ONE, SCOPE_ALL = "one", "all"
SERVER_LIMIT = 25  # servers one shared ban may reach in one go
CONFIRM_SECONDS = 60
ENFORCE_GAP = 60.0  # seconds between enforcing the same name on the same server


class SharedBans:
    def __init__(self, ctx: Ctx, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.ctx = ctx
        self.repo = SharedBanRepo(ctx.db)
        self.clock = clock
        self.enforced: dict[tuple[str, str], float] = {}

    async def reach(self, row: ServerRow, action: str) -> list[tuple[ServerRow, str]]:
        """The servers of this server's game that have a command for ``action``, with that command."""
        if not row.template:
            return []
        out = []
        for other in await self.ctx.servers.list():
            if other.gone_at is not None or (other.template or "").lower() != row.template.lower():
                continue
            template = await self.ctx.settings.get(action, scope=other.shard_id)
            if isinstance(template, str) and template:
                out.append((other, template))
        return out[:SERVER_LIMIT]

    async def ask(self, interaction: discord.Interaction, row: ServerRow, name: str, action: str,
                  reason: str | None, on_yes: Callable[[discord.Interaction], Awaitable[None]]) -> bool:
        """Show who is reached and ask. False if nothing can be done (already answered)."""
        if not row.template:
            await reply(interaction, f"AMP didn't say which game {escape(row.name)} is, so there is no list of "
                                     "servers to share a ban with.")
            return False
        targets = await self.reach(row, action)
        if not targets:
            await reply(interaction, f"No server of this game has a {action} command. An admin can add them "
                                     "under Moderation commands in `/setup server`.")
            return False
        names = ", ".join(escape(t.name) for t, _ in targets)
        word = {"ban": "Ban", "unban": "Unban"}[action]
        embed = discord.Embed(title=f"{word} {name} on {len(targets)} servers?"[:256], colour=0xE0A33C,
                              description="The same game on every server below. The name stays on the shared "
                                          "list, so a server that is offline now gets it when the player joins."
                              if action == "ban" else "Removes the name from the shared list.")
        embed.add_field(name="Servers", value=names[:1000], inline=False)
        if reason:
            embed.add_field(name="Reason", value=escape(reason), inline=False)
        embed.set_footer(text="Only you can answer this. Each server is audited.")
        view = Confirm(interaction.user.id, on_yes, f"{word} on {len(targets)} servers", timeout=CONFIRM_SECONDS,
                       origin=interaction)
        await reply(interaction, embed=embed, view=view)
        return True

    async def apply(self, interaction: discord.Interaction, row: ServerRow, name: str, action: str,
                    reason: str | None) -> None:
        """The confirmed step: store (or remove), then send to every reachable server."""
        game = (row.template or "").lower()
        node = f"player.moderate.{action}.shared"
        await interaction.response.edit_message(content=f"Confirmed: {action} **{escape(name)}** on every server "
                                                        "of this game.", embed=None, view=None)
        if action == "ban":
            added = await self.repo.add(game, name, reason, interaction.user.id)
            if added is None:
                await reply(interaction, "The shared ban list for this game is full.", ephemeral=False)
                return
        else:
            await self.repo.remove(game, name)
        sent, failed = [], []
        for target, template in await self.reach(row, action):
            line = fill(template, name=name, reason=reason or "no reason given")
            try:
                await self.ctx.port.send_console(target.shard_id, line)
            except Exception as exc:  # noqa: BLE001 - one server being down must not stop the rest
                log.warning("shared %s on %s failed: %s", action, target.name, exc)
                failed.append((target, short_error(exc)))
            else:
                sent.append(target)
        await self.ctx.audit.record(node, actor_id=interaction.user.id, shard_id=row.shard_id, target=name,
                                    result="ok" if not failed else "failed",
                                    detail={"servers": len(sent), "failed": [t.name for t, _ in failed],
                                            **({"reason": reason} if reason else {})})
        verb = {"ban": "Banned", "unban": "Unbanned"}[action]
        text = f"{verb} **{escape(name)}** on {len(sent)} server{'s' if len(sent) != 1 else ''}."
        if failed:
            text += (f" These didn't answer: {', '.join(escape(t.name) for t, _ in failed)}. "
                     + ("They get the ban when the player joins." if action == "ban"
                        else "Unban them there by hand."))
        await reply(interaction, text + f" (asked by {interaction.user.mention})", ephemeral=False)

    async def listing(self, interaction: discord.Interaction, row: ServerRow) -> None:
        await thinking(interaction)
        if not row.template:
            await reply(interaction, "AMP didn't say which game that server is, so there is no shared list.")
            return
        bans = await self.repo.for_game(row.template.lower())
        if not bans:
            await reply(interaction, f"Nobody is on the shared ban list for {escape(row.name)}'s game.")
            return
        lines = [f"**{escape(b.name)}**" + (f" · {escape(b.reason)}" if b.reason else "") +
                 (f" · <@{b.added_by}>" if b.added_by else "") for b in bans[:40]]
        more = f"\n…and {len(bans) - 40} more" if len(bans) > 40 else ""
        embed = discord.Embed(title="Shared ban list", description=("\n".join(lines) + more)[:4000],
                              colour=0xE0A33C)
        await reply(interaction, embed=embed)

    # ---------------------------------------------------------------- relay listener

    async def __call__(self, event: ServerEvent) -> None:
        """A banned name joined a server of the game: send that server's ban (or kick) command."""
        if not isinstance(event, PlayerJoined):
            return
        row = await self.ctx.servers.get(event.server)
        if row is None or not row.template:
            return
        name = event.player.name
        ban = await self.repo.get(row.template.lower(), name)
        if ban is None:
            return
        key = (row.shard_id, name.lower())
        now = self.clock()
        if now - self.enforced.get(key, -ENFORCE_GAP) < ENFORCE_GAP:
            return
        self.enforced[key] = now
        for action in ("ban", "kick"):
            template = await self.ctx.settings.get(action, scope=row.shard_id)
            if isinstance(template, str) and template:
                break
        else:
            return  # this server has neither command; nothing to send
        try:
            await self.ctx.port.send_console(row.shard_id, fill(template, name=name, reason=ban.reason or "shared ban"))
        except Exception as exc:  # noqa: BLE001
            log.warning("could not enforce the shared ban of %s on %s: %s", name, row.name, plain_error(exc))
            return
        await self.ctx.audit.record("player.shared_ban.enforce", shard_id=row.shard_id, target=name,
                                    detail={"command": action})
        await self.ctx.post(MOD_CHANNEL, f"🚫 **{escape(name)}** is on the shared ban list and joined "
                                         f"**{escape(row.name)}**. Sent the {action} command.")
