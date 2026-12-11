# SPDX-License-Identifier: AGPL-3.0-or-later
# ruff: noqa: F811  (pytest fixtures db and h are imported from test_bot)
"""AMP's Networking tab (Min, 2026-12-11): no port, no private address, only the "Public host / IP" value."""

from __future__ import annotations

import dataclasses
import re
from types import SimpleNamespace
from typing import Any

import pytest

from portcullis.amp.network import read_snapshot
from portcullis.bot.alerting import AlertRouter
from portcullis.bot.cards import add_route, diagnostics_embed, network_notes, status_embed
from portcullis.bot.direct import NET_ALERTS_KEY, SHOW_HOST_KEY
from portcullis.bot.extras import extras_of
from portcullis.bot.netwatch import NetWatch
from portcullis.core.gameinfo import SettingView, find_map, find_mods, game_info
from portcullis.core.network import (
    GatewayInfo,
    NetworkSnapshot,
    PortIssue,
    PublicationInfo,
    RouteInfo,
    SpireInfo,
    TunnelInfo,
    findings,
    public_host,
    redact,
    route_for,
)
from portcullis.core.types import ServerState, ServerStatus
from portcullis_api.errors import AmpError
from tests.test_bot import (  # noqa: F401
    SURVIVAL,
    Harness,
    db,
    h,
)
from tests.test_monitoring import channels

# What must never reach Discord, in any text.
PRIVATE = ("10.1.2.3", "192.168.0.7", "172.16.5.5", "100.64.1.2", "127.0.0.1", "169.254.1.1", "fd00::1",
           "fe80::1", "::1", "[fd00::1]:25565")
LEAK = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])|:\d{4,5}\b")


# ------------------------------------------------------------------ what may be shown


@pytest.mark.parametrize(("raw", "shown"), [
    ("8.8.8.8", "8.8.8.8"), (" 20.10.5.9 ", "20.10.5.9"), ("20.10.5.9:25565", "20.10.5.9"),
    ("Play.MyGame.net", "play.mygame.net"), ("play.mygame.net:27015", "play.mygame.net"),
    ("play.mygame.net.", "play.mygame.net"), ("2606:4700:4700::1111", "2606:4700:4700::1111"),
    ("[2606:4700:4700::1111]:25565", "2606:4700:4700::1111"),
])
def test_public_host_accepts_public_addresses_and_drops_the_port(raw: str, shown: str) -> None:
    assert public_host(raw) == shown


@pytest.mark.parametrize("raw", [
    *PRIVATE, "0.0.0.0", "192.168.1.1:25565", "::ffff:192.168.0.7", "224.0.0.1", "999.1.1.1", "localhost",
    "nas.local", "box.lan", "x.internal", "host.ts.net", "single", "-bad.example.com", "a b.com", "http://x.com",
    "user@x.com", "x.com/path", "", "   ", None, 12345, ["8.8.8.8"], "a" * 300,
])
def test_public_host_refuses_everything_else(raw: object) -> None:
    assert public_host(raw) is None


def test_redact_removes_addresses_and_ports() -> None:
    text = "tunnel 10.0.0.4:8443 to [fd00::1]:25565 via 100.64.9.9 and 8.8.8.8, listen :27015, fe80::1 ok"
    out = redact(text)
    assert not LEAK.search(out) and "fe80" not in out and "fd00" not in out
    assert out.count("[hidden]") >= 5
    assert redact("plain words stay") == "plain words stay"


# ------------------------------------------------------------------ what AMP reports


def snapshot(**kw: Any) -> NetworkSnapshot:
    spires = {"s1": SpireInfo("s1", "Azure West", public_host="20.1.1.1", public=True),
              "s2": SpireInfo("s2", "Home", public_host="192.168.0.7")}
    base: dict[str, Any] = {"spires": spires, "shard_spire": {SURVIVAL: "s2"}}
    return NetworkSnapshot(**{**base, **kw})


def test_findings_say_what_is_wrong_in_words_only() -> None:
    snap = snapshot(
        tunnels=(TunnelInfo("t1", "s1", "s2", up=False, phase="Down"),
                 TunnelInfo("t2", "s1", "s2", up=False, phase="Connecting"),  # coming up: not a problem
                 TunnelInfo("t3", "s1", "s2", up=True)),
        publications=(PublicationInfo("p1", "s1", SURVIVAL, True, "TunnelDown"),
                      PublicationInfo("p2", "s1", SURVIVAL, True, "Active"),
                      PublicationInfo("p3", "s1", SURVIVAL, False, "PortConflict")),  # disabled: ignored
        gateways=(GatewayInfo("g1", SURVIVAL, "s1", True, "Active", running_without_route=True),
                  GatewayInfo("g2", SURVIVAL, "s1", True, "Error")))
    found = findings(snap)
    assert sorted(f.key for f in found) == ["gateway:g1", "gateway:g2", "publication:p1", "tunnel:t1"]
    assert all(not LEAK.search(f.text) for f in found)
    assert "Azure West" in next(f for f in found if f.kind == "tunnel").text
    assert "its tunnel is down" in next(f for f in found if f.kind == "publication").text
    assert findings(snapshot()) == []


def test_route_shows_the_public_host_only_when_allowed_and_public() -> None:
    snap = snapshot(gateways=(GatewayInfo("g1", SURVIVAL, "s1", True, "Active"),))
    assert route_for(snap, SURVIVAL, show_host=False) == RouteInfo(via="Azure West")
    assert route_for(snap, SURVIVAL, show_host=True).host == "20.1.1.1"
    private = route_for(snapshot(), SURVIVAL, show_host=True)  # no gateway: its own spire holds a LAN address
    assert private.host is None and private.via is None
    assert route_for(snap, "unknown", show_host=True).via is None  # an unknown server never crashes


def test_nothing_in_the_snapshot_types_can_hold_a_port() -> None:
    """The adapter has nowhere to put one: no field of these dataclasses is a port or a bind address."""
    for cls in (SpireInfo, TunnelInfo, PublicationInfo, GatewayInfo, PortIssue, NetworkSnapshot):
        names = {f.name for f in dataclasses.fields(cls)} - {"port_issues"}
        assert not {n for n in names if "port" in n or "bind" in n or "address" in n}, cls


# ------------------------------------------------------------------ cards


def status(state: ServerState = ServerState.RUNNING) -> ServerStatus:
    return ServerStatus(id=SURVIVAL, state=state)  # type: ignore[arg-type,call-arg]


def every_text(embed: Any) -> str:
    parts = [embed.title or "", embed.description or "", getattr(embed.footer, "text", "") or ""]
    for f in embed.fields:
        parts += [f.name, f.value]
    return "\n".join(parts)


async def test_cards_never_carry_a_port_or_a_private_address(h: Harness) -> None:
    row = await h.ctx.servers.find("Survival")
    assert row is not None
    hostile = RouteInfo(via="Azure 10.1.2.3:8443", host="192.168.0.7:25565",
                        problem="tunnel 100.64.1.2:51820 down, [fd00::1]:25565 refused, listen :27015")
    text = every_text(status_embed(row, status(), route=hostile))
    assert not LEAK.search(text) and "fd00" not in text and "192.168" not in text
    assert "Public host" not in text  # a private "public host" is not shown at all
    ok = every_text(status_embed(row, status(), route=RouteInfo(via="Azure West", host="20.1.1.1")))
    assert "20.1.1.1" in ok and "Azure West" in ok
    port_form = every_text(status_embed(row, status(), route=RouteInfo(host="20.1.1.1:25565")))
    assert "25565" not in port_form and "20.1.1.1" in port_form  # even a good host loses its port


async def test_diagnostics_notes_are_yes_or_no(h: Harness) -> None:
    row = await h.ctx.servers.find("Survival")
    assert row is not None
    snap = snapshot(port_issues=(PortIssue(SURVIVAL, conflict=True), PortIssue(SURVIVAL, not_listening=True),
                                 PortIssue("other", conflict=True)), firewall_running=False)
    notes = network_notes(snap, SURVIVAL.upper())
    assert len(notes) == 3 and all(not re.search(r"\d{3,}", n) for n in notes)
    assert network_notes(None, SURVIVAL) == []
    text = every_text(diagnostics_embed(row, status(), None, network=notes))
    assert "claims one of this server's ports" in text and "firewall agent isn't running" in text
    embed = status_embed(row, status())
    before = len(embed.fields)
    add_route(embed, None)
    assert len(embed.fields) == before


# ------------------------------------------------------------------ reading AMP


def spire_item(**kw: Any) -> SimpleNamespace:
    base = {"id": "s1", "display_name": "Azure West", "public_host": "20.1.1.1", "is_publicly_routable": True}
    return SimpleNamespace(**{**base, **kw})


class FakeNetClient:
    def __init__(self, fail: set[str] | None = None) -> None:
        self.fail = fail or set()
        listen_ports = [SimpleNamespace(shard_id="ABC", conflict=True, running=True, listening=True, port=25565)]
        self.spires_datastores = SimpleNamespace(
            get_spires=lambda: self._call("spires", [spire_item()]),
            get_spires_ports=lambda sid: self._call("ports", listen_ports))
        tunnel = SimpleNamespace(id="t1", front_spire_id="s1", back_spire_id="s2", permanent_for_entry_node=False,
                                 status=SimpleNamespace(up=False, phase="Down"), address="10.9.9.9", port=51820)
        self.networking = SimpleNamespace(
            get_networking_tunnels=lambda: self._call("tunnels", [tunnel]),
            get_networking_publications=lambda: self._call("pubs", []),
            get_networking_gateways=lambda: self._call("gateways", []),
            get_networking_firewall=lambda: self._call("firewall", SimpleNamespace(running=True)))

    async def _call(self, name: str, value: Any) -> Any:
        if name in self.fail:
            raise AmpError("denied")
        return value


async def test_read_snapshot_keeps_names_and_states_but_no_addresses() -> None:
    snap = await read_snapshot(FakeNetClient(), {"x": "s1"})
    assert snap is not None
    assert snap.spires["s1"].name == "Azure West" and snap.spires["s1"].public_host == "20.1.1.1"
    assert snap.tunnels[0].up is False and snap.port_issues == (PortIssue("abc", conflict=True),)
    dumped = repr(snap)
    assert "10.9.9.9" not in dumped and "51820" not in dumped and "25565" not in dumped


async def test_read_snapshot_tolerates_a_denied_account() -> None:
    assert await read_snapshot(FakeNetClient({"spires", "tunnels", "pubs", "gateways", "firewall"}), {}) is None
    partial = await read_snapshot(FakeNetClient({"firewall", "ports"}), {})
    assert partial is not None and partial.firewall_running is None and partial.port_issues == ()


# ------------------------------------------------------------------ route alerts


async def test_route_alert_needs_two_reads_and_says_when_it_is_back(h: Harness) -> None:
    sent = channels(h, 600)
    await h.ctx.settings.set("alert_channel", 600)
    watch = NetWatch(h.ctx, AlertRouter(h.ctx))
    broken = snapshot(publications=(PublicationInfo("p1", "s1", SURVIVAL, True, "TunnelDown"),))

    async def read(snap: NetworkSnapshot | None) -> None:
        h.port.network = snap
        extras_of(h.ctx)._net = None  # no cache between reads
        await watch.tick()

    await read(broken)
    assert sent[600].sent == []  # one read could be a tunnel flapping
    await read(broken)
    assert len(sent[600].sent) == 1 and "published port" in sent[600].sent[0]["content"]
    assert not LEAK.search(sent[600].sent[0]["content"])
    await read(broken)
    assert len(sent[600].sent) == 1  # not repeated
    await read(snapshot())
    assert len(sent[600].sent) == 2 and "Back to normal" in sent[600].sent[1]["content"]


async def test_route_alerts_can_be_switched_off(h: Harness) -> None:
    sent = channels(h, 600)
    await h.ctx.settings.set("alert_channel", 600)
    await h.ctx.settings.set(NET_ALERTS_KEY, False)
    watch = NetWatch(h.ctx, AlertRouter(h.ctx))
    h.port.network = snapshot(tunnels=(TunnelInfo("t1", "s1", "s2", up=False, phase="Down"),))
    for _ in range(3):
        extras_of(h.ctx)._net = None
        await watch.tick()
    assert sent[600].sent == []


async def test_the_card_lines_follow_the_owners_switch(h: Harness) -> None:
    h.port.network = snapshot(gateways=(GatewayInfo("g1", SURVIVAL, "s1", True, "Active"),))
    extras = extras_of(h.ctx)
    first = await extras.for_card(SURVIVAL)
    assert first.route is not None and first.route.via == "Azure West" and first.route.host is None  # off by default
    await h.ctx.settings.set(SHOW_HOST_KEY, True)
    second = await extras.for_card(SURVIVAL)
    assert second.route is not None and second.route.host == "20.1.1.1"


# ------------------------------------------------------------------ game info


def sv(field: str, value: str, label: str = "", **kw: Any) -> SettingView:
    return SettingView(field=field, label=label or field, value=value, **kw)


def test_map_comes_from_the_nearest_named_setting_and_skips_secrets() -> None:
    items = [sv("Level", "PEI"), sv("MapName", "Washington"), sv("MapSize", "4000"), sv("MapPassword", "hunter2"),
             sv("RconKey", "x"), sv("Secret.Map", "nope", secret=True), sv("MapUrl", "https://x.y/z")]
    assert find_map(items) == "Washington"
    assert find_map([sv("Map", "true"), sv("World", "")]) is None
    assert find_map([sv("Map", "x" * 200)]) == "x" * 59 + "…"


def test_mods_are_counted_and_switches_are_not_lists() -> None:
    count, shown = find_mods([sv("Mods", "a, b, c, d, e, f, g")])
    assert count == 7 and shown == ("a", "b", "c", "d", "e")
    assert find_mods([sv("EnableMods", "true"), sv("Mods", "true"), sv("Mods.Folder", "x,y")]) == (0, ())
    assert find_mods([sv("ModPassword", "a,b")]) == (0, ())


def test_game_info_bundles_version_map_and_mods() -> None:
    info = game_info([sv("Map", "Procedural Map"), sv("Mods", "a,b")], version=" 1.20.4 ")
    assert (info.version, info.map_name, info.mod_count) == ("1.20.4", "Procedural Map", 2)
    assert game_info([]).empty and not info.empty
