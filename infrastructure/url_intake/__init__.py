"""Stage 1. Canonicalize an audit target without doing any DNS lookups."""

import re
from ipaddress import IPv4Address, IPv6Address, ip_address
from urllib.parse import quote, urlsplit, urlunsplit

MAX_URL = 2048
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_PRIVATE_SUFFIXES = (
    ".localhost",
    ".local",
    ".localdomain",
    ".internal",
    ".lan",
    ".home",
    ".home.arpa",
    ".corp",
    ".onion",
    ".invalid",
)


def public_ip(value: str) -> IPv4Address | IPv6Address:
    """Apply the same destination policy to literals and every DNS result."""
    ip = ip_address(value)
    if (
        "%" in value
        or not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_loopback
    ):
        raise ValueError("blocked_destination")
    if isinstance(ip, IPv6Address):
        if ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.is_site_local:
            raise ValueError("blocked_destination")
    elif str(ip) == "168.63.129.16":  # Azure platform virtual address
        raise ValueError("blocked_destination")
    return ip


def _host(host: str) -> str:
    if ":" in host:
        return f"[{public_ip(host)}]"
    name = host.encode("idna").decode("ascii").lower().removesuffix(".")
    labels = name.split(".")
    if (
        len(name) > 253
        or len(labels) < 2
        or name.endswith(_PRIVATE_SUFFIXES)
        or not all(_LABEL.fullmatch(label) for label in labels)
    ):
        raise ValueError("invalid_host")
    # An all-numeric or hexadecimal final label might trigger a resolver's
    # legacy octal, hexadecimal, or shortened IPv4 syntax. Require strict IPv4.
    if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", labels[-1]):
        return str(public_ip(name))
    return name


def normalize_url(url: str) -> str:
    """Accept absolute HTTPS on port 443. Preserve path/query and drop fragments."""
    if (
        not isinstance(url, str)
        or not 1 <= len(url) <= MAX_URL
        or "\\" in url
        or any(not c.isprintable() or c.isspace() for c in url)
    ):
        raise ValueError("invalid_url")
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.port not in (None, 443)
        or "%" in parts.netloc
    ):
        raise ValueError("invalid_url")
    host = parts.hostname
    authority = f"[{host}]" if ":" in host else host
    if parts.netloc.lower() not in (authority, authority + ":443"):
        raise ValueError("invalid_authority")
    safe = "/%:@!$&'()*+,;=-._~"
    result = urlunsplit(
        (
            "https",
            _host(host),
            quote(parts.path or "/", safe=safe),
            quote(parts.query, safe=safe + "?"),
            "",
        )
    )
    if len(result) > MAX_URL:
        raise ValueError("url_too_long")
    return result
