# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every slash command, by module. See ``docs/SETUP.md`` section 8.4 for the list and who may use what.

Handlers are plain methods taking an interaction, so tests call them with a fake interaction;
``register`` only wires them into a ``CommandTree``.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from discord import app_commands

from portcullis.bot.ack import AckButton
from portcullis.bot.admin import AdminModule
from portcullis.bot.alerting import GROUP_WINDOW, AlertRouter
from portcullis.bot.alerts import Alerts
from portcullis.bot.auditlog import AuditLog
from portcullis.bot.backups import ScheduleModule
from portcullis.bot.base import Access, Ctx, Module
from portcullis.bot.board import StatusBoard
from portcullis.bot.community import CommunityModule, WhitelistDecision
from portcullis.bot.digest import Digest
from portcullis.bot.direct import DirectModule
from portcullis.bot.events import EventCancel, EventGoing, EventModule
from portcullis.bot.guard import StaffAlerts
from portcullis.bot.joins import JoinWatch
from portcullis.bot.livecard import LiveCards
from portcullis.bot.maintenance import MaintenanceModule
from portcullis.bot.monitor import Monitor
from portcullis.bot.netwatch import NetWatch
from portcullis.bot.notify import NotifyModule
from portcullis.bot.players import PlayersModule
from portcullis.bot.polls import PollClose, PollModule, PollVote
from portcullis.bot.rules import AlertRuleModule
from portcullis.bot.safety import SafetyModule
from portcullis.bot.server import ServerModule
from portcullis.bot.setup import SetupModule

__all__ = ["Access", "Ctx", "Modules", "DYNAMIC_ITEMS"]

log = logging.getLogger(__name__)

# Buttons that must keep working after a restart (their state is in the custom id).
DYNAMIC_ITEMS = (WhitelistDecision, PollVote, PollClose, EventGoing, EventCancel, AckButton)


class Modules:
    def __init__(self, ctx: Ctx) -> None:
        self.ctx = ctx
        self._failing: dict[str, tuple[int, str]] = {}  # job name -> (failures in a row, last error)
        if ctx.board is None:
            ctx.board = StatusBoard(ctx)
        if ctx.live_cards is None:
            ctx.live_cards = LiveCards(ctx)
        self.server = ServerModule(ctx)
        self.setup = SetupModule(ctx)
        self.community = CommunityModule(ctx)
        self.polls = PollModule(ctx)
        self.admin = AdminModule(ctx)
        self.notify = NotifyModule(ctx)
        self.events = EventModule(ctx)
        self.schedules = ScheduleModule(ctx)
        # One router for every alert, so grouping and cooldowns see crashes, load and updates together.
        self.router = AlertRouter(ctx, window=GROUP_WINDOW)
        self.alerts = Alerts(ctx, router=self.router)
        self.monitor = Monitor(ctx, self.router)
        self.rules = AlertRuleModule(ctx)
        self.joins = JoinWatch(ctx)
        self.digest = Digest(ctx)
        self.players = PlayersModule(ctx)
        self.safety = SafetyModule(ctx)  # adds to /setup, so it registers after self.setup
        self.netwatch = NetWatch(ctx, self.router)
        self.maintenance = MaintenanceModule(ctx, self.router)  # adds to /monitor
        self.direct = DirectModule(ctx)  # adds to /admin, so it registers after self.admin
        self.audit_feed = AuditLog(ctx)
        self.staff_alerts = StaffAlerts(ctx)
        ctx.audit.listeners += [self.audit_feed, self.staff_alerts]

    def all(self) -> list[Module]:
        return [self.server, self.setup, self.community, self.polls, self.notify, self.events, self.schedules,
                self.rules, self.monitor, self.admin, self.players, self.safety, self.maintenance, self.direct]

    async def tick(self) -> None:
        """Once a minute: event reminders, load and backup alerts, alert rules, the daily summary and milestones."""
        for name, job in (("events", self.events.tick), ("alerts", self.alerts.tick),
                          ("alert rules", self.rules.tick), ("digest", self.digest.tick),
                          ("monitoring", self.monitor.tick), ("network", self.netwatch.tick)):
            try:
                await job()
            except Exception as exc:  # one failing job must not stop the others
                self.job_failed(name, exc)
            else:
                self._failing.pop(name, None)

    def job_failed(self, name: str, exc: Exception) -> None:
        """The first failure of a job gets a traceback; the same failure again one line, then a reminder every
        hour, so a problem that repeats every minute doesn't bury the log. Another error or a recovery resets it."""
        key = f"{type(exc).__name__}: {exc}"
        count, _ = self._failing.get(name, (0, key))
        if name in self._failing and self._failing[name][1] != key:
            count = 0
        self._failing[name] = (count + 1, key)
        if count == 0:
            log.error("the %s job failed", name, exc_info=exc)
        elif count % 60 == 0:
            log.warning("the %s job is still failing (%d times in a row): %s", name, count + 1, key)

    async def close(self) -> None:
        """Stop the background work the modules own. One failing step never skips the others."""
        steps: list[tuple[str, Callable[[], Awaitable[None]]]] = [
            ("server countdowns and restore watchers", self.server.close),
            ("audit feed", self.audit_feed.close),
            ("staff alerts", self.staff_alerts.close),
            ("history and update watch", self.monitor.close),
            ("pending alerts", self.router.close),
        ]
        if self.ctx.live_cards is not None:
            steps.insert(0, ("live cards", self.ctx.live_cards.close))
        for name, step in steps:
            try:
                await step()
            except Exception:  # noqa: BLE001 - shutting down: log it and keep going
                log.exception("could not stop the %s cleanly", name)

    def register(self, tree: app_commands.CommandTree) -> None:
        for module in self.all():
            module.register(tree)
