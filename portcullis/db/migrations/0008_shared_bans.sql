-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Names banned on every server of one game (the AMP template), so a ban reaches servers that were offline
-- when it was given and servers added later.
CREATE TABLE shared_bans (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    game      TEXT NOT NULL COLLATE NOCASE,
    name      TEXT NOT NULL COLLATE NOCASE,
    reason    TEXT,
    added_by  INTEGER,
    added_at  TEXT NOT NULL,
    UNIQUE (game, name)
);
