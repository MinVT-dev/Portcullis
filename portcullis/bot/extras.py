# SPDX-License-Identifier: AGPL-3.0-or-later
"""The extra lines on a status card: game info, how players reach the server, maintenance.

Everything here is optional and best effort. A read that fails, times out or isn't allowed gives no line, never
an error on the card. Results are cached so the live cards (every 2 to 5 minutes, every server) don't turn
into a flood of AMP calls: game info for ten minutes, the network picture for one.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from portcullis.bot.base import Ctx
from portcullis.bot.direct import SHOW_HOST_KEY
from portcullis.bot.maintenance import maintenance_for, maintenance_line
from portcullis.core.network import NetworkSnapshot, RouteInfo, route_for
from portcullis.core.types import GameInfo

log = logging.getLogger(__name__)

INFO_TTL, NET_TTL, TIMEOUT = 600.0, 120.0, 4.0


@dataclass
class CardExtras:
    info: GameInfo | None = None
    route: RouteInfo | None = None
    maintenance: str | None = None

    def kwargs(self) -> dict[str, Any]:
        return {"info": self.info, "route": self.route, "maintenance": self.maintenance}


@dataclass
class Extras:
    ctx: Ctx
    clock: Any = time.monotonic
    _info: dict[str, tuple[float, GameInfo | None]] = field(default_factory=dict)
    _net: tuple[float, NetworkSnapshot | None] | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def info(self, shard_id: str) -> GameInfo | None:
        now = self.clock()
        hit = self._info.get(shard_id)
        if hit is not None and now - hit[0] < INFO_TTL:
            return hit[1]
        try:
            value: GameInfo | None = await asyncio.wait_for(self.ctx.port.game_info(shard_id), TIMEOUT)  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001 - a card without these lines is fine
            log.debug("game info for %s unavailable: %s", shard_id, exc)
            value = hit[1] if hit else None
        self._info[shard_id] = (now, value)
        return value

    async def snapshot(self) -> NetworkSnapshot | None:
        async with self._lock:  # one read for all the cards of a refresh pass
            now = self.clock()
            if self._net is not None and now - self._net[0] < NET_TTL:
                return self._net[1]
            try:
                snap = await asyncio.wait_for(self.ctx.port.network_snapshot(), TIMEOUT * 2)
            except Exception as exc:  # noqa: BLE001
                log.debug("network picture unavailable: %s", exc)
                snap = self._net[1] if self._net else None
            self._net = (now, snap)
            return snap

    async def for_card(self, shard_id: str, now: datetime | None = None) -> CardExtras:
        out = CardExtras()
        info = await self.info(shard_id)
        out.info = info if info is not None and not info.empty else None
        snap = await self.snapshot()
        if snap is not None:
            show = bool(await self.ctx.settings.get(SHOW_HOST_KEY, False))
            route = route_for(snap, shard_id.lower(), show_host=show)
            out.route = route if (route.via or route.host or route.problem) else None
        maint = await maintenance_for(self.ctx, shard_id, now)
        out.maintenance = maintenance_line(maint) if maint else None
        return out


def extras_of(ctx: Ctx) -> Extras:
    """The one ``Extras`` of this bot, made on first use."""
    found = getattr(ctx, "extras", None)
    if found is None:
        found = Extras(ctx)
        ctx.extras = found  # type: ignore[attr-defined]
    return found  # type: ignore[no-any-return]
