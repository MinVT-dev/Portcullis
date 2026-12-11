# SPDX-License-Identifier: AGPL-3.0-or-later
"""AMP's networking models -> ``portcullis.core.network`` values.

Only names, ids, switches and states are copied. Addresses, ports, interface names and keys that AMP
returns here (tunnel addresses, listen ports, public ports, bind addresses) are dropped on purpose; the one
address kept is a spire's *Public host / IP* field, and ``core.network.public_host`` decides if it may be shown.
"""

from __future__ import annotations

import logging
from typing import Any

from portcullis.core.network import (
    GatewayInfo,
    NetworkSnapshot,
    PortIssue,
    PublicationInfo,
    SpireInfo,
    TunnelInfo,
)
from portcullis_api.errors import AmpError

log = logging.getLogger(__name__)
MAX_SPIRES = 10  # spires whose port map is read for conflicts


def _text(value: Any) -> str | None:
    """An enum, a root model or a plain string, as text."""
    if value is None:
        return None
    value = getattr(value, "root", value)
    value = getattr(value, "value", value)
    return str(value)


def _state(status: Any) -> str | None:
    return _text(getattr(status, "state", None) or getattr(status, "phase", None))


def spire_info(item: Any) -> SpireInfo:
    return SpireInfo(id=str(item.id), name=getattr(item, "display_name", None) or "a machine",
                     public_host=getattr(item, "public_host", None) or None,
                     public=bool(getattr(item, "is_publicly_routable", False)))


def tunnel_info(item: Any) -> TunnelInfo:
    status = getattr(item, "status", None)
    return TunnelInfo(id=str(item.id), front=str(item.front_spire_id), back=str(item.back_spire_id),
                      up=getattr(status, "up", None), phase=_text(getattr(status, "phase", None)),
                      permanent=bool(getattr(item, "permanent_for_entry_node", False)))


def publication_info(item: Any) -> PublicationInfo:
    return PublicationInfo(id=str(item.id), front=str(item.front_spire_id), shard=str(item.shard_id).lower(),
                           enabled=bool(item.enabled), state=_state(getattr(item, "status", None)))


def gateway_info(item: Any) -> GatewayInfo:
    return GatewayInfo(id=str(item.id), shard=str(item.shard_id).lower(), front=str(item.front_spire_id),
                       enabled=bool(item.enabled), state=_state(getattr(item, "status", None)),
                       running_without_route=bool(getattr(item, "running_without_route", False)))


async def _try(call: Any) -> Any:
    """One read; ``None`` when this account may not read it or AMP is older than the spec."""
    try:
        return await call
    except AmpError as exc:
        log.info("network read skipped: %s", getattr(exc, "status", None) or type(exc).__name__)
        return None


async def read_snapshot(client: Any, shard_spire: dict[str, str]) -> NetworkSnapshot | None:
    """The whole picture, or ``None`` when the account can't read any of it."""
    spires = await _try(client.spires_datastores.get_spires())
    tunnels = await _try(client.networking.get_networking_tunnels())
    pubs = await _try(client.networking.get_networking_publications())
    gateways = await _try(client.networking.get_networking_gateways())
    firewall = await _try(client.networking.get_networking_firewall())
    if all(x is None for x in (spires, tunnels, pubs, gateways, firewall)):
        return None
    issues: list[PortIssue] = []
    for item in (spires or [])[:MAX_SPIRES]:
        ports = await _try(client.spires_datastores.get_spires_ports(item.id))
        for entry in ports or []:
            if entry.shard_id is None:
                continue
            conflict = bool(entry.conflict)
            silent = bool(entry.running) and entry.listening is False
            if conflict or silent:
                issues.append(PortIssue(shard=str(entry.shard_id).lower(), conflict=conflict, not_listening=silent))
    return NetworkSnapshot(
        spires={str(s.id): spire_info(s) for s in spires or []},
        tunnels=tuple(tunnel_info(t) for t in tunnels or []),
        publications=tuple(publication_info(p) for p in pubs or []),
        gateways=tuple(gateway_info(g) for g in gateways or []),
        port_issues=tuple(issues),
        firewall_running=None if firewall is None else bool(firewall.running),
        shard_spire=shard_spire,
    )
