from __future__ import annotations

import ipaddress
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ipaddress import IPv4Network, IPv6Network


def parse_network_list(networks: str) -> list[IPv4Network | IPv6Network]:
    """Parse a comma-separated list of CIDR networks."""
    if len(networks.strip()) == 0:
        return []
    return [ipaddress.ip_network(network.strip()) for network in networks.split(",")]
