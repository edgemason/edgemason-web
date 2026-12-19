from __future__ import annotations

from ipaddress import IPv4Network, IPv6Network, ip_address

from fastapi import Request

IPNetwork = IPv4Network | IPv6Network


def _in_trusted(ip_str: str, trusted: list[IPNetwork]) -> bool:
    try:
        addr = ip_address(ip_str)
    except ValueError:
        return False
    return any(addr in net for net in trusted)


def client_ip(request: Request, trusted: list[IPNetwork]) -> str:
    peer = request.client.host if request.client and request.client.host else "unknown"
    if not trusted or peer == "unknown" or not _in_trusted(peer, trusted):
        return peer

    xff = request.headers.get("x-forwarded-for")
    if not xff:
        return peer

    for raw in reversed(xff.split(",")):
        candidate = raw.strip()
        if not candidate:
            continue
        try:
            addr = ip_address(candidate)
        except ValueError:
            continue
        if not any(addr in net for net in trusted):
            return str(addr)

    return peer
