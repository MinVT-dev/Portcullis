# SPDX-License-Identifier: AGPL-3.0-or-later
"""Finding a game's version, map and mods without knowing the game.

AMP 3 describes every setting of a server (``EffectiveSetting``: a spec with the field name, the label,
the category and a few flags, plus the current value). Portcullis reads those, so a game it has never
seen still gets a map or mod line when its template names the settings in a recognisable way. Nothing
here lists games: the only knowledge is a few common words for "the map".

Secrets are never read: a setting marked secret or hidden, or one whose name says password, token or key,
is skipped, and so is anything that looks like a switch ("true", "false", "0", "1").
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from portcullis.core.types import GameInfo

MAP_WORDS = ("map", "mapname", "levelname", "level", "worldname", "world", "scenario", "currentmap",
             "startingmap", "defaultmap", "servermap", "mission", "gamemap")
# A name containing one of these is never the map itself ("map size", "world seed", "map url").
MAP_NOT = ("seed", "size", "type", "url", "path", "file", "password", "pvp", "mode", "template", "rotation",
           "cycle", "vote", "generator", "difficulty", "enabled", "wipe", "save")
SECRET_WORDS = ("password", "passwd", "token", "secret", "apikey", "api key", "rcon", "key")
MOD_WORD = re.compile(r"(?<![a-z])(mods?|modlist|workshop|modpack)(?![a-z])", re.I)
MOD_NOT = re.compile(r"(?<![a-z])(enable|enabled|allow|require|required|only|auto|update|updates|folder|path|"
                     r"url|download|install|check|verify|validate|use|using|max|min|limit|count|port|delay|"
                     r"timeout|slots|workshop id)(?![a-z])", re.I)
MAP_LENGTH, MOD_LENGTH, MOD_SHOWN, MOD_SCAN = 60, 40, 5, 500
_SWITCH = {"true", "false", "0", "1", "yes", "no", "on", "off", "enabled", "disabled", "none", "null", ""}


@dataclass(frozen=True)
class SettingView:
    """The few fields of an AMP setting this module reads."""

    field: str
    label: str = ""
    value: str = ""
    secret: bool = False
    hidden: bool = False
    separator: str | None = None
    special: str = ""


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _skip(setting: SettingView) -> bool:
    if setting.secret or setting.hidden:
        return True
    name = f"{setting.field} {setting.label}".lower()
    return any(word in name for word in SECRET_WORDS)


def _clean(text: str, limit: int) -> str:
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= limit else one_line[: limit - 1] + "…"


def find_map(settings: Iterable[SettingView]) -> str | None:
    """The value of the setting whose name is the nearest to "map" in the order of ``MAP_WORDS``."""
    best: tuple[int, str] | None = None
    for s in settings:
        value = s.value.strip()
        if _skip(s) or value.lower() in _SWITCH or "/" in value and value.startswith(("http", "/")):
            continue
        names = {_plain(s.field), _plain(s.label)}
        if any(any(bad in n for bad in MAP_NOT) for n in names if n):
            continue
        rank = min((MAP_WORDS.index(n) for n in names if n in MAP_WORDS), default=None)
        if rank is not None and (best is None or rank < best[0]):
            best = (rank, value)
    return _clean(best[1], MAP_LENGTH) if best else None


def _entries(setting: SettingView) -> list[str]:
    value = setting.value.strip()
    if not value:
        return []
    seps = [setting.separator] if setting.separator else []
    seps += ["\n", ",", ";"]
    for sep in seps:
        if sep and sep.strip(" ") in value or sep == "\n" and "\n" in value:
            parts = [p.strip() for p in value.replace("\r", "").split(sep.strip(" ") or sep)]
            return [p for p in parts if p][:MOD_SCAN]
    return [value]


def find_mods(settings: Iterable[SettingView]) -> tuple[int, tuple[str, ...]]:
    """(how many entries, the first few) of the mod list setting. A switch such as "Enable mods" is not a list."""
    best: tuple[int, list[str]] = (0, [])
    for s in settings:
        if _skip(s):
            continue
        name = f"{s.field} {s.label}"
        if not MOD_WORD.search(re.sub(r"[_\-.]", " ", name)) or MOD_NOT.search(re.sub(r"[_\-.]", " ", name)):
            continue
        if s.value.strip().lower() in _SWITCH:
            continue
        entries = _entries(s)
        if len(entries) > best[0]:
            best = (len(entries), entries)
    return best[0], tuple(_clean(e, MOD_LENGTH) for e in best[1][:MOD_SHOWN])


def game_info(settings: Iterable[SettingView], *, version: str | None = None) -> GameInfo:
    items = list(settings)
    count, shown = find_mods(items)
    clean_version = _clean(version, 40) if version and version.strip() else None
    return GameInfo(version=clean_version, map_name=find_map(items), mods=shown, mod_count=count)
