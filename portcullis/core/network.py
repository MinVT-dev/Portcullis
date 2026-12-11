# SPDX-License-Identifier: AGPL-3.0-or-later
"""AMP 3's Networking tab, reduced to what Portcullis may say about it.

The rules (Min, 2026-12-11), enforced here and by tests/test_network.py:

* **No port is ever shown**, to anyone, including the bot owner.
* **No private address is ever shown**: not a LAN, loopback, link-local, CGNAT or Tailscale (100.64.0.0/10)
  address, not a tunnel address, not a bind address.
* The **only** address that may be shown is what is saved in AMP's *Public host / IP* field of a spire
  (Spire > Settings > Networking), and only when it really is public. It is never worked out from endpoints,
  tunnels or publications.

Everything else here is names and yes/no.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field

_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_PRIVATE_SUFFIXES = (".local", ".lan", ".internal", ".home", ".localdomain", ".intranet", ".corp", ".private",
                     ".home.arpa", ".invalid", ".localhost", ".test", ".example", ".onion", ".ts.net")
_ADDRESS = re.compile(r"\[?(?:\d{1,3}\.){3}\d{1,3}\]?(?::\d{1,5})?|\[[0-9a-fA-F:]{2,}\](?::\d{1,5})?|"
                      r"(?<![\w:])(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}(?![\w:])|:\d{2,5}\b")
HIDDEN = "[hidden]"


def public_host(value: object) -> str | None:
    """The host to show for a spire's *Public host / IP* value, or None if nothing may be shown.

    A port in the value is dropped. A scheme or path is rejected. An IP must be globally routable; a name must
    look like a public DNS name (at least two labels, no private suffix).
    """
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if not text or len(text) > 253 or any(c.isspace() or ord(c) < 32 for c in text) or "/" in text or "@" in text:
        return None
    if text.startswith("["):  # [v6] or [v6]:port
        end = text.find("]")
        if end < 0:
            return None
        text = text[1:end]
    elif text.count(":") == 1:  # host:port or v4:port
        text = text.split(":", 1)[0]
    text = text.rstrip(".")
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        pass
    else:
        if ip.version == 6 and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        return str(ip) if ip.is_global and not ip.is_multicast else None
    if text.replace(".", "").isdigit():  # 999.1.1.1 and the like: a broken address, not a name
        return None
    labels = text.split(".")
    if len(labels) < 2 or text == "localhost" or text.endswith(_PRIVATE_SUFFIXES) or labels[-1].isdigit():
        return None
    return text if all(_LABEL.match(label) for label in labels) else None


def redact(text: str) -> str:
    """Remove anything that looks like an IP address or a port from free text. For any AMP text that
    could reach Discord from the network features. The route texts below don't include AMP's text at all."""
    return _ADDRESS.sub(HIDDEN, text)


# --------------------------------------------------------------------------- what AMP reports


@dataclass(frozen=True)
class SpireInfo:
    id: str
    name: str
    public_host: str | None = None  # the raw field value; only ``public_host()`` of it may be shown
    public: bool = False  # AMP says it is publicly routable


@dataclass(frozen=True)
class TunnelInfo:
    id: str
    front: str  # spire ids
    back: str
    up: bool | None
    phase: str | None = None
    permanent: bool = False  # an entry node's own tunnel


@dataclass(frozen=True)
class PublicationInfo:
    id: str
    front: str
    shard: str
    enabled: bool
    state: str | None = None


@dataclass(frozen=True)
class GatewayInfo:
    id: str
    shard: str
    front: str
    enabled: bool
    state: str | None = None
    running_without_route: bool = False


@dataclass(frozen=True)
class PortIssue:
    shard: str
    conflict: bool = False
    not_listening: bool = False


@dataclass(frozen=True)
class NetworkSnapshot:
    spires: dict[str, SpireInfo] = field(default_factory=dict)
    tunnels: tuple[TunnelInfo, ...] = ()
    publications: tuple[PublicationInfo, ...] = ()
    gateways: tuple[GatewayInfo, ...] = ()
    port_issues: tuple[PortIssue, ...] = ()
    firewall_running: bool | None = None
    shard_spire: dict[str, str] = field(default_factory=dict)  # server id -> spire id

    def spire_name(self, spire_id: str) -> str:
        info = self.spires.get(spire_id)
        return info.name if info else "a machine"


# --------------------------------------------------------------------------- what to say about it

OK_PUBLICATION = frozenset({"active", "disabled", "pending", "shardstopped", "tunnelprovisioning"})
OK_GATEWAY = frozenset({"active", "disabled", "provisioning", "awaitingshard", "connecting"})
FAULT_TEXT = {"tunneldown": "its tunnel is down", "tunnelfault": "its tunnel has a fault",
              "tunnelunavailable": "its tunnel is unavailable", "portconflict": "its port is claimed twice",
              "error": "AMP reports an error", "shardmissing": "AMP can't find the server",
              "portrefmissing": "the published port no longer exists", "portprivate": "the port is private"}


@dataclass(frozen=True)
class Finding:
    """One thing wrong with the routes. ``key`` stays the same while it stays wrong. ``text`` never carries
    an address or a port."""

    key: str
    kind: str  # "tunnel", "publication", "gateway"
    text: str
    server: str | None = None  # the affected server's id, when there is one


def _norm(state: str | None) -> str:
    return re.sub(r"[^a-z]", "", (state or "").lower())


def findings(snap: NetworkSnapshot) -> list[Finding]:
    out: list[Finding] = []
    for t in snap.tunnels:
        if t.up is False and t.phase not in ("Provisioning", "Connecting"):
            out.append(Finding(f"tunnel:{t.id}", "tunnel",
                               f"The tunnel between **{snap.spire_name(t.front)}** and **{snap.spire_name(t.back)}** "
                               "is down."))
    for p in snap.publications:
        state = _norm(p.state)
        if p.enabled and state and state not in OK_PUBLICATION:
            why = FAULT_TEXT.get(state, "AMP reports a problem")
            out.append(Finding(f"publication:{p.id}", "publication",
                               f"A published port on **{snap.spire_name(p.front)}** isn't working: {why}.", p.shard))
    for g in snap.gateways:
        state = _norm(g.state)
        if g.enabled and g.running_without_route:
            out.append(Finding(f"gateway:{g.id}", "gateway",
                               f"The server runs but players can't reach it through **{snap.spire_name(g.front)}**: "
                               "it started without its route. Restart it to engage the route.", g.shard))
        elif g.enabled and state and state not in OK_GATEWAY:
            out.append(Finding(f"gateway:{g.id}", "gateway",
                               f"The route through **{snap.spire_name(g.front)}** has a fault.", g.shard))
    return out


@dataclass(frozen=True)
class RouteInfo:
    """What a status card says about how players reach a server. Names and a yes/no, plus the public host
    only when the owner allowed it and AMP's *Public host / IP* field holds a public address."""

    via: str | None = None  # name of the front spire the server is routed or published through
    host: str | None = None  # already passed through ``public_host``
    problem: str | None = None


def route_for(snap: NetworkSnapshot, shard_id: str, *, show_host: bool) -> RouteInfo:
    front: str | None = None
    for g in snap.gateways:
        if g.shard == shard_id and g.enabled:
            front = g.front
            break
    if front is None:
        for p in snap.publications:
            if p.shard == shard_id and p.enabled:
                front = p.front
                break
    own = snap.shard_spire.get(shard_id)
    host_spire = front or own
    via = snap.spire_name(front) if front else None
    host = None
    if show_host and host_spire is not None and host_spire in snap.spires:
        host = public_host(snap.spires[host_spire].public_host)
    problem = next((f.text for f in findings(snap) if f.server == shard_id), None)
    return RouteInfo(via=via, host=host, problem=problem)
