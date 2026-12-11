# SPDX-License-Identifier: AGPL-3.0-or-later
"""Direct control: the few actions that can destroy a server's state or data.

Force kill, restoring a backup and deleting a backup are *direct controls*. Rules:

* The **bot owner** (a hard-coded Discord user id from ``PORTCULLIS_OWNER_IDS``, not a server's
  owner and not an operator role) may always use them.
* Nobody else may, unless the owner granted it **for that one instance** (a user or a role).
* A grant never covers **AMP's own instance**, and a stored grant for it is ignored.
* While a lockdown is on, only the owner may use them (the grant is paused, not deleted).

This file is the pure decision; ``portcullis.bot.direct`` reads the settings and asks it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

GRANTS_KEY = "direct_grants"  # server scope: {"users": [ids], "roles": [ids]}
BACKUP_FIRST_KEY = "backup_before_update"  # server scope: bool, default False
GRANT_LIMIT = 10  # users and roles each; also what one Discord select menu allows

KILL, RESTORE, DELETE = "server.power.kill", "backup.restore", "backup.delete"
DIRECT_NODES = frozenset({KILL, RESTORE, DELETE})

# How AMP's own instance (the controller, not a game) might be named. AMP 3 shards are game servers and the
# bot has found no controller among them, so this is a net for a server that is, or is named like, AMP itself.
OWN_TEMPLATES = frozenset({"ads", "ads01", "adsmodule", "amp", "ampcore", "amp3", "controller"})
OWN_NAMES = frozenset({"amp", "amp3", "ads", "ads01", "ampcore", "controller"})


def is_amp_own(template: str | None, name: str | None) -> bool:
    """Is this server AMP's own instance, by template slug or name?"""
    slug = "".join(c for c in (template or "").lower() if c.isalnum())
    plain = "".join(c for c in (name or "").lower() if c.isalnum())
    return slug in OWN_TEMPLATES or plain in OWN_NAMES


@dataclass(frozen=True)
class Grants:
    users: frozenset[int] = field(default_factory=frozenset)
    roles: frozenset[int] = field(default_factory=frozenset)

    def to_json(self) -> dict[str, list[int]]:
        return {"users": sorted(self.users), "roles": sorted(self.roles)}

    @property
    def empty(self) -> bool:
        return not self.users and not self.roles


def _ids(value: object) -> frozenset[int]:
    if not isinstance(value, list):
        return frozenset()
    return frozenset(v for v in value if isinstance(v, int) and not isinstance(v, bool) and v > 0)


def parse_grants(value: object) -> Grants:
    if not isinstance(value, dict):
        return Grants()
    return Grants(users=_ids(value.get("users")), roles=_ids(value.get("roles")))


def clamp(ids: Iterable[int]) -> frozenset[int]:
    return frozenset(sorted(set(ids))[:GRANT_LIMIT])


def may_use(*, owner: bool, user_id: int, role_ids: Iterable[int], grants: Grants, own_instance: bool,
            locked: bool = False) -> bool:
    """The whole rule. ``locked``: a lockdown is on, so only the owner passes."""
    if owner:
        return True
    if own_instance or locked:
        return False
    return user_id in grants.users or bool(grants.roles & set(role_ids))
