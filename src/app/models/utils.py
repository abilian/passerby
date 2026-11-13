from __future__ import annotations

import enum
import ipaddress
from typing import TYPE_CHECKING

from sqlalchemy import Enum

if TYPE_CHECKING:
    from ipaddress import IPv4Network, IPv6Network


def string_enum(enum_class: type[enum.Enum], length: int = 16) -> Enum:
    """Store an enum by value in a plain string column.

    No native database type: those outlive their tables on PostgreSQL
    and complicate migrations.
    """
    return Enum(
        enum_class,
        values_callable=lambda members: [m.value for m in members],
        native_enum=False,
        length=length,
    )


def parse_network_list(networks: str) -> list[IPv4Network | IPv6Network]:
    """Parse a comma-separated list of CIDR networks."""
    if len(networks.strip()) == 0:
        return []
    return [ipaddress.ip_network(network.strip()) for network in networks.split(",")]
