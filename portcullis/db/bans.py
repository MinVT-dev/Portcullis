# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared ban list (migration 0008)."""

from __future__ import annotations

from dataclasses import dataclass

from portcullis.db.database import Database, now_iso

LIMIT = 500  # names per game; a list this long is a different tool's job


@dataclass(frozen=True)
class SharedBan:
    game: str
    name: str
    reason: str | None
    added_by: int | None
    added_at: str


class SharedBanRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def add(self, game: str, name: str, reason: str | None, by: int | None) -> bool | None:
        """True if added, False if it was already there, None if the list for this game is full."""
        if await self.get(game, name) is not None:
            return False
        if len(await self.for_game(game)) >= LIMIT:
            return None
        await self.db.conn.execute(
            "INSERT INTO shared_bans (game, name, reason, added_by, added_at) VALUES (?, ?, ?, ?, ?)",
            (game, name, reason, by, now_iso()))
        return True

    async def remove(self, game: str, name: str) -> bool:
        cur = await self.db.conn.execute("DELETE FROM shared_bans WHERE game = ? AND name = ?", (game, name))
        return cur.rowcount > 0

    async def get(self, game: str, name: str) -> SharedBan | None:
        async with self.db.conn.execute(
                "SELECT game, name, reason, added_by, added_at FROM shared_bans WHERE game = ? AND name = ?",
                (game, name)) as cur:
            row = await cur.fetchone()
        return SharedBan(**dict(row)) if row else None

    async def for_game(self, game: str) -> list[SharedBan]:
        async with self.db.conn.execute(
                "SELECT game, name, reason, added_by, added_at FROM shared_bans WHERE game = ? "
                "ORDER BY added_at DESC, id DESC", (game,)) as cur:
            return [SharedBan(**dict(r)) for r in await cur.fetchall()]
