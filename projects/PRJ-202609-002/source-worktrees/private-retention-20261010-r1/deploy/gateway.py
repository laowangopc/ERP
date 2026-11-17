"""Render the bounded Caddy LAN gateway configuration.

The application remains loopback-only.  This module deliberately only renders
text; installation, firewall changes, certificate trust and service creation
belong to the centre-host installer.
"""

from __future__ import annotations

import ipaddress
import json
import re
from pathlib import Path


CADDY_VERSION = "2.11.4"
SCHEMA = "function-agents-lan-gateway/1"


def _port(value: int, name: str) -> int:
    if type(value) is not int or not 1024 <= value <= 65535:
        raise ValueError(f"{name} must be an integer port in 1024..65535")
    return value


def _address(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("address must be an IPv4 string")
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise ValueError("address must be an IPv4 address") from exc
    if address.version != 4 or not any(address in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("LAN gateway requires a private IPv4 address")
    return str(address)


def _storage(value: str | Path) -> str:
    """Return a Caddy-safe local D: path; never accept a UNC path."""

    raw = str(value)
    if raw.startswith(("\\\\", "//")):
        raise ValueError("Caddy storage must be local; UNC paths are refused")
    if not re.match(r"^[A-Za-z]:[\\/]", raw):
        raise ValueError("Caddy storage must be an absolute drive path")
    if raw[:1].upper() != "D":
        raise ValueError("Caddy storage must be on D: runtime volume")
    path = Path(raw)
    # A drive root would make accidental broad cleanup possible and is not a
    # valid per-install storage location.
    if len(raw.rstrip("\\/")) <= 3:
        raise ValueError("Caddy storage must be a task subdirectory")
    return raw.replace("\\", "/").rstrip("/")


def _q(value: str) -> str:
    # JSON string escaping is a strict subset of the Caddyfile quoted string
    # syntax and also handles paths containing spaces safely.
    return json.dumps(value, ensure_ascii=True)


def _site(
    *,
    address: str,
    public_port: int,
    backend_port: int,
    public_origin: str,
    label: str,
) -> str:
    backend = f"127.0.0.1:{backend_port}"
    escaped_ip = re.escape(address)
    # Origin is checked before the reverse proxy rewrites it.  A browser
    # request without Origin is permitted only for a read-only bearer tool
    # request; all unsafe browser writes require same-origin Origin.
    return f'''https://{address}:{public_port} {{
    bind {address}
    tls internal

    @foreign_origin {{
        header Origin *
        not header Origin {public_origin}
    }}
    @unsafe_missing_origin {{
        method POST PUT PATCH DELETE
        not header Origin *
        not {{
            path /api/tools/*
            header_regexp Authorization "^Bearer[ \\t]+[^ \\t]+$"
        }}
    }}

    handle @foreign_origin {{
        respond "origin not allowed" 403
    }}
    handle @unsafe_missing_origin {{
        respond "origin required for write" 403
    }}
    handle {{
        request_body {{
            max_size 16MB
        }}
        reverse_proxy {backend} {{
            # The backend trusts only loopback.  Preserve the public origin
            # for the browser while presenting loopback headers upstream.
            header_up Host {backend}
            header_up Origin "http://{backend}"
            header_up X-Forwarded-Proto http
            header_up X-Forwarded-Host "{public_origin}"
            header_down -Server
            # Ensure authentication cookies are marked Secure at the TLS edge.
            # Existing Secure attributes may be repeated harmlessly.
            header_down Set-Cookie "(?i)^(.*)$" "$1; Secure"
            header_down Location "^http://{escaped_ip}:{backend_port}(.*)$" "https://{address}:{public_port}$1"
            transport http {{
                dial_timeout 5s
                response_header_timeout 30s
            }}
        }}
    }}
}}
'''


def render(
    address: str,
    portal_port: int,
    finance_port: int,
    portal_backend: int,
    finance_backend: int,
    storage: str | Path,
) -> str:
    """Render a deterministic, private-IP-only Caddyfile.

    The positional signature is consumed by ``deploy.host``.  Ports must all
    be distinct so an accidentally swapped public/backend listener cannot
    expose the application directly.
    """

    address = _address(address)
    portal_port = _port(portal_port, "portal_port")
    finance_port = _port(finance_port, "finance_port")
    portal_backend = _port(portal_backend, "portal_backend")
    finance_backend = _port(finance_backend, "finance_backend")
    if len({portal_port, finance_port, portal_backend, finance_backend}) != 4:
        raise ValueError("gateway ports must be distinct")
    storage = _storage(storage)
    portal_origin = f"https://{address}:{portal_port}"
    finance_origin = f"https://{address}:{finance_port}"
    return f'''# Generated by function-agents integration; Caddy v{CADDY_VERSION}
# Schema: {SCHEMA}; private LAN ingress only; do not expose to the Internet.
{{
    admin off
    persist_config off
    auto_https disable_redirects
    skip_install_trust
    storage file_system {_q(storage)}
    servers {{
        protocols h1 h2
        timeouts {{
            read_body 20s
            read_header 10s
            write 60s
            idle 2m
        }}
        # IP-literal clients omit SNI. Host routing and Origin checks above
        # still bind requests to this one private IP; no client TLS auth is used.
    }}
}}

{_site(address=address, public_port=portal_port, backend_port=portal_backend, public_origin=portal_origin, label="portal")}
{_site(address=address, public_port=finance_port, backend_port=finance_backend, public_origin=finance_origin, label="finance")}
'''


__all__ = ["CADDY_VERSION", "SCHEMA", "render"]

