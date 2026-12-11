# SPDX-License-Identifier: AGPL-3.0-or-later
"""Route alerts: a tunnel, a published port or a gateway that stopped working.

A server can show **Online** in AMP while players can't reach it: its tunnel to the public machine is down, its
gateway never engaged, or its published port faulted. Once a minute this reads AMP's Networking tab (cached,
so it is really every two minutes) and alerts when the same problem is seen on two reads in a row, then says
when it clears. The alert names servers and machines only: never an address or a port (``core.network``).
Turn it off with ``/admin network``.
"""

from __future__ import annotations

import logging

from portcullis.bot.alerting import Alert, AlertRouter
from portcullis.bot.base import Ctx
from portcullis.bot.direct import NET_ALERTS_KEY
from portcullis.bot.extras import extras_of
from portcullis.core.network import Finding, findings

log = logging.getLogger(__name__)

CONFIRM_READS = 2  # a problem must show on this many reads in a row: tunnels flap while they come up


class NetWatch:
    def __init__(self, ctx: Ctx, router: AlertRouter) -> None:
        self.ctx = ctx
        self.router = router
        self.seen: dict[str, int] = {}
        self.announced: dict[str, Finding] = {}

    async def tick(self) -> None:
        if await self.ctx.settings.get(NET_ALERTS_KEY, True) is False:
            return
        snap = await extras_of(self.ctx).snapshot()
        if snap is None:
            return
        current = {f.key: f for f in findings(snap)}
        for key in list(self.seen):
            if key not in current:
                del self.seen[key]
        for key, finding in current.items():
            self.seen[key] = self.seen.get(key, 0) + 1
            if self.seen[key] >= CONFIRM_READS and key not in self.announced:
                self.announced[key] = finding
                await self.router.send(Alert(kind="route", server=finding.server, severity="bad", cooldown=False,
                                             title="Players can't reach a server" if finding.server else "Route down",
                                             text=f"🔌 {finding.text}"))
        for key in [k for k in self.announced if k not in current]:
            finding = self.announced.pop(key)
            await self.router.send(Alert(kind="route_ok", server=finding.server, severity="good", ping=False,
                                         cooldown=False, title="Route back",
                                         text=f"✅ Back to normal: {finding.text}"))
