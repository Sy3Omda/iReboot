"""Address classification shared by config validation and public-IP checks."""

import ipaddress


def is_public_unicast(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    mapped_ipv4 = getattr(address, "ipv4_mapped", None)
    return (
        address.is_global
        and not address.is_multicast
        and not (mapped_ipv4 is not None and mapped_ipv4.is_multicast)
    )
