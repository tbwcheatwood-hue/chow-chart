"""Offline phone-pairing QR code helpers.

Reuses the pure-Python QR encoder already shipped in ``chow_chart.lan`` and
adds: crisp white/black SVG output with a four-module quiet zone, LAN and
Tailscale address discovery, strict origin validation, single-use five-minute
pairing tokens, and two mountable HTTP handlers (``/api/phone-qr`` and the
``/?pair=...`` token exchange).
"""

from __future__ import annotations

import ipaddress
import os
import secrets
import socket
import struct
import threading
import time
from urllib.parse import parse_qs, quote, urlencode, urlparse

from .lan import (
    SESSION_TTL,
    _server_state,
    _send_json,
    encode_qr,
    http_url,
    is_loopback,
    is_wildcard,
)
from .services.common import HearthError

PAIR_TTL_SECONDS = 300
QUIET_ZONE = 4
DEFAULT_VIEW = "meal-plan"
VIEWS = ("meal-plan", "week", "shop", "today", "recipes", "pantry")
VIEW_LABELS = {
    "meal-plan": "Meal Plan",
    "week": "Week",
    "shop": "Shopping List",
    "today": "Today",
    "recipes": "Recipes",
    "pantry": "Pantry",
}
MAX_PAIR_TOKENS = 512
_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
_DOCKER_BRIDGE_NET = ipaddress.ip_network("172.17.0.0/16")
_VIRTUAL_IFACE_PREFIXES = (
    "docker",
    "br-",
    "veth",
    "virbr",
    "podman",
    "cni",
    "flannel",
    "cali",
    "weave",
    "vnet",
    "vmnet",
    "vboxnet",
    "dummy",
    "lxc",
    "lxd",
    "kube",
)
_PHYSICAL_IFACE_PREFIXES = (
    "wl",
    "en",
    "eth",
    "em",
)

_PAIR_LOCK = threading.Lock()
_PAIR_TOKENS: dict[str, dict] = {}


# --------------------------------------------------------------------------- QR


def qr_svg(text: str, *, pixel_size: int | None = None) -> str:
    """Return a minimal black/white SVG QR with an explicit 4-module quiet zone."""
    modules = encode_qr(str(text))
    size = len(modules)
    span = size + QUIET_ZONE * 2
    dims = f' width="{pixel_size}" height="{pixel_size}"' if pixel_size else f' width="{span}" height="{span}"'
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {span} {span}"{dims} '
        f'shape-rendering="crispEdges" role="img" aria-label="QR code">',
        f'<rect width="{span}" height="{span}" fill="#FFFFFF"/>',
    ]
    for y, row in enumerate(modules):
        for x, dark in enumerate(row):
            if dark:
                parts.append(
                    f'<rect x="{x + QUIET_ZONE}" y="{y + QUIET_ZONE}" width="1" height="1" fill="#000000"/>'
                )
    parts.append("</svg>")
    return "".join(parts)


def qr_data_uri(text: str) -> str:
    from urllib.parse import quote as _quote

    return "data:image/svg+xml;charset=utf-8," + _quote(qr_svg(text), safe="")


# ------------------------------------------------------------------- addresses


def valid_views() -> tuple[str, ...]:
    return VIEWS


def normalize_view(view) -> str | None:
    if isinstance(view, str):
        value = view.strip().lower()
        if value in VIEWS:
            return value
    return None


def classify_ip(address: str) -> str | None:
    """Return wifi_lan, tailscale, or None for unusable addresses."""
    try:
        ip = ipaddress.ip_address(str(address or "").strip().strip("[]"))
    except ValueError:
        return None
    if ip.version != 4:
        return None
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        return None
    if ip in _TAILSCALE_NET:
        return "tailscale"
    if ip.is_private:
        return "wifi_lan"
    return None


def _usable_ip(address: str) -> bool:
    return classify_ip(address) is not None


def _is_virtual_interface(name: str) -> bool:
    lowered = str(name or "").strip().lower()
    return any(lowered.startswith(prefix) for prefix in _VIRTUAL_IFACE_PREFIXES)


def _is_physical_interface(name: str) -> bool:
    lowered = str(name or "").strip().lower()
    return any(lowered.startswith(prefix) for prefix in _PHYSICAL_IFACE_PREFIXES)


def _is_container_address(address: str) -> bool:
    """Docker's default bridge is never the right phone address when Wi-Fi exists."""
    try:
        return ipaddress.ip_address(str(address or "").strip()) in _DOCKER_BRIDGE_NET
    except ValueError:
        return False


def _interface_addresses() -> list[tuple[str, str]]:
    """IPv4 addresses per interface on Linux, using SIOCGIFADDR. No packets sent."""
    found: list[tuple[str, str]] = []
    try:
        import fcntl
    except ImportError:
        return found
    try:
        names = socket.if_nameindex()
    except OSError:
        return found
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for _index, name in names:
            try:
                packed = struct.pack("256s", name[:15].encode("utf-8"))
                result = fcntl.ioctl(probe.fileno(), 0x8915, packed)  # SIOCGIFADDR
                address = socket.inet_ntoa(result[20:24])
            except OSError:
                continue
            if _usable_ip(address):
                found.append((name, address))
    finally:
        probe.close()
    return found


def _route_probe_addresses() -> list[str]:
    addresses: list[str] = []
    for target in (("8.8.8.8", 80), ("192.0.2.1", 80), ("10.255.255.255", 80)):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(target)
            address = probe.getsockname()[0]
        except OSError:
            continue
        finally:
            probe.close()
        if _usable_ip(address):
            addresses.append(address)
    return addresses


def _hostname_addresses() -> list[str]:
    try:
        rows = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    addresses = []
    for row in rows:
        address = row[4][0]
        if _usable_ip(address) and address not in addresses:
            addresses.append(address)
    return addresses


def _probe_addresses() -> list[tuple[str, str]]:
    """Best-effort list of (interface or label, ipv4) without network traffic.

    Virtual bridge/container interfaces are skipped; physical interfaces come
    before route and hostname probes.
    """
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    physical: list[tuple[str, str]] = []
    other: list[tuple[str, str]] = []
    for name, address in _interface_addresses():
        if _is_virtual_interface(name) or address in seen:
            continue
        seen.add(address)
        if _is_physical_interface(name) and not _is_container_address(address):
            physical.append((name, address))
        else:
            other.append((name, address))
    physical.sort(key=lambda pair: (not pair[0].lower().startswith(("wl", "en", "eth")), pair[0]))
    found.extend(physical)
    for address in _route_probe_addresses():
        if address not in seen:
            seen.add(address)
            other.append(("route", address))
    for address in _hostname_addresses():
        if address not in seen:
            seen.add(address)
            other.append(("hostname", address))
    other.sort(key=lambda pair: (not _is_physical_interface(pair[0]), _is_container_address(pair[1]), pair[0]))
    found.extend(other)
    return found


def _tailscale_hostname() -> str | None:
    """Local Tailscale MagicDNS name when it can be read without network calls."""
    env_name = (os.environ.get("CHOW_TAILSCALE_HOST") or "").strip().lower()
    if env_name:
        candidate = env_name.split("://", 1)[-1].split("/", 1)[0].strip()
        if candidate.endswith(".ts.net") and "@" not in candidate and " " not in candidate:
            return candidate
    candidates = []
    try:
        candidates.append(socket.gethostname())
    except OSError:
        pass
    try:
        candidates.append(socket.getfqdn())
    except OSError:
        pass
    for raw in candidates:
        name = str(raw or "").strip().lower().rstrip(".")
        if name.endswith(".ts.net") and " " not in name and ".." not in name:
            return name
    return None


def _kind_label(kind: str) -> str:
    if kind == "tailscale":
        return "Tailscale"
    if kind == "custom":
        return "Configured URL"
    return "Wi-Fi / LAN"


def _clean_host(value) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or any(ch in text for ch in "/\\@?#\r\n\t "):
        return None
    if "://" in text or "@" in text:
        return None
    text = text.strip("[]")
    if not text or text.lower() in {"localhost", "127.0.0.1", "::1"}:
        return None
    try:
        ip = ipaddress.ip_address(text)
        if ip.version == 4:
            return text if _usable_ip(text) else None
        return text if ip.is_global or ip.is_private and not ip.is_loopback else None
    except ValueError:
        if ":" in text or " " in text or "/" in text:
            return None
        return text.lower()
    return None


def _public_origin(public_url: str | None) -> tuple[str, str] | None:
    raw = public_url if public_url is not None else os.environ.get("CHOW_PUBLIC_URL")
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return None
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    if parsed.username or parsed.password:
        return None
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return None
    path = parsed.path or "/"
    if not path.endswith("/"):
        path += "/"
    origin = f"{parsed.scheme}://{parsed.netloc}{path}"
    return origin, host


def _origin_entry(origin: str, port: int) -> dict | None:
    parsed = urlparse(origin)
    host = (parsed.hostname or "").strip()
    if not host:
        return None
    return {
        "url": origin,
        "host": host,
        "port": parsed.port or port,
        "kind": "custom",
        "label": _kind_label("custom"),
    }


def detect_addresses(
    bound_host: str,
    port: int,
    public_url: str | None = None,
    extra_hosts: list[str] | None = None,
    *,
    probe_addresses: list[tuple[str, str]] | None = None,
) -> list[dict]:
    """Return ordered reachable QR origins: custom, Wi-Fi/LAN, then Tailscale.

    Never returns loopback or localhost targets.
    """
    entries: list[dict] = []
    seen_urls: set[str] = set()
    seen_hosts: set[str] = set()

    def add(entry: dict | None) -> None:
        if not entry:
            return
        url = entry["url"]
        if url in seen_urls:
            return
        entry_host = str(entry.get("host") or "").lower()
        if not entry_host or entry_host in {"localhost", "127.0.0.1", "::1"}:
            return
        if is_loopback(entry_host):
            return
        seen_urls.add(url)
        seen_hosts.add(entry_host)
        entries.append(entry)

    custom = _public_origin(public_url)
    if custom:
        add(_origin_entry(custom[0], int(port)))
    elif public_url is not None and not _public_origin(public_url):
        raise HearthError("bad_config", "The configured public URL must be an http(s) URL without a user name.")

    bound = (bound_host or "").strip().strip("[]")
    bound_loopback = is_loopback(bound) or bound.lower() == "localhost"
    wildcard = is_wildcard(bound)

    if not bound_loopback and not wildcard:
        kind = classify_ip(bound)
        if kind:
            add(
                {
                    "url": http_url(bound, int(port)),
                    "host": bound,
                    "port": int(port),
                    "kind": kind,
                    "label": _kind_label(kind),
                }
            )
        else:
            cleaned = _clean_host(bound)
            if cleaned:
                kind = "tailscale" if cleaned.endswith(".ts.net") else "wifi_lan"
                add(
                    {
                        "url": http_url(cleaned, int(port)),
                        "host": cleaned,
                        "port": int(port),
                        "kind": kind,
                        "label": _kind_label(kind),
                    }
                )

    if extra_hosts:
        for raw in extra_hosts:
            if isinstance(raw, dict):
                candidate = raw.get("host") or raw.get("url")
                if isinstance(raw.get("url"), str) and raw["url"].startswith(("http://", "https://")):
                    origin = raw["url"]
                    if not origin.endswith("/"):
                        origin += "/"
                    add(_origin_entry(origin, int(port)))
                    continue
            else:
                candidate = raw
            cleaned = _clean_host(candidate if isinstance(candidate, str) else None)
            if not cleaned:
                continue
            kind = classify_ip(cleaned) or ("tailscale" if cleaned.endswith(".ts.net") else "wifi_lan")
            add(
                {
                    "url": http_url(cleaned, int(port)),
                    "host": cleaned,
                    "port": int(port),
                    "kind": kind,
                    "label": _kind_label(kind),
                }
            )

    ranks: dict[str, int] = {}

    def mark(url: str, penalty: int) -> None:
        if penalty < ranks.get(url, 99):
            ranks[url] = penalty

    probes = _probe_addresses() if probe_addresses is None else list(probe_addresses)
    for name, address in probes:
        if _is_virtual_interface(name):
            continue
        kind = classify_ip(address)
        if not kind:
            continue
        if name.lower().startswith("tailscale"):
            kind = "tailscale"
        entry = {
            "url": http_url(address, int(port)),
            "host": address,
            "port": int(port),
            "kind": kind,
            "label": _kind_label(kind),
        }
        add(entry)
        penalty = 0
        if kind == "wifi_lan" and not _is_physical_interface(name):
            penalty = 1
        if _is_container_address(address):
            penalty = 10
        mark(entry["url"], penalty)

    tailscale_name = _tailscale_hostname()
    if tailscale_name:
        add(
            {
                "url": http_url(tailscale_name, int(port)),
                "host": tailscale_name,
                "port": int(port),
                "kind": "tailscale",
                "label": _kind_label("tailscale"),
            }
        )

    priority = {"custom": 0, "wifi_lan": 1, "tailscale": 2}
    def _sort_key(entry: dict):
        container = _is_container_address(entry["host"]) or ranks.get(entry["url"], 0) >= 10
        penalty = 10 if container else ranks.get(entry["url"], 0)
        return (priority.get(entry["kind"], 9) + penalty, penalty, entry["url"])

    entries.sort(key=_sort_key)
    return entries


def reachability(bound_host: str, public_url: str | None = None) -> tuple[bool, str | None]:
    """Return (lan_reachable, warning). Loopback-only binds are not phone reachable."""
    custom = _public_origin(public_url)
    if custom:
        return True, None
    bound = (bound_host or "").strip().strip("[]")
    if is_loopback(bound) or bound.lower() == "localhost":
        return (
            False,
            "This server is listening only on 127.0.0.1. Restart it with --host 0.0.0.0 to open it on Wi-Fi or Tailscale.",
        )
    return True, None


# ---------------------------------------------------------------- pair tokens


def _prune_locked(now: float) -> None:
    for key in [key for key, value in _PAIR_TOKENS.items() if value["expires"] <= now]:
        _PAIR_TOKENS.pop(key, None)
    if len(_PAIR_TOKENS) > MAX_PAIR_TOKENS:
        ordered = sorted(_PAIR_TOKENS, key=lambda key: _PAIR_TOKENS[key]["expires"])
        for key in ordered[: len(_PAIR_TOKENS) - MAX_PAIR_TOKENS]:
            _PAIR_TOKENS.pop(key, None)


def mint_pair_token(view: str = DEFAULT_VIEW, ttl: float = PAIR_TTL_SECONDS, *, now: float | None = None) -> str:
    normalized = normalize_view(view)
    if normalized is None:
        raise HearthError("bad_query", "Use view=meal-plan, week, shop, today, recipes, or pantry.")
    current = time.time() if now is None else float(now)
    lifetime = float(PAIR_TTL_SECONDS if ttl is None else ttl)
    if lifetime <= 0:
        lifetime = float(PAIR_TTL_SECONDS)
    token = secrets.token_urlsafe(24)
    with _PAIR_LOCK:
        _prune_locked(current)
        _PAIR_TOKENS[token] = {"view": normalized, "expires": current + lifetime, "used": False}
    return token


def consume_pair_token(token: str, *, now: float | None = None) -> str | None:
    if not isinstance(token, str) or not token:
        return None
    current = time.time() if now is None else float(now)
    with _PAIR_LOCK:
        _prune_locked(current)
        entry = _PAIR_TOKENS.pop(token, None)
        if entry is None or entry.get("used"):
            return None
        if entry["expires"] <= current:
            return None
        return entry["view"]


def reset_pair_tokens() -> None:
    with _PAIR_LOCK:
        _PAIR_TOKENS.clear()


def pair_token_count() -> int:
    with _PAIR_LOCK:
        _prune_locked(time.time())
        return len(_PAIR_TOKENS)


# ------------------------------------------------------------------ HTTP glue


def _query_first(query, name: str):
    if not query:
        return None
    value = query.get(name)
    if isinstance(value, (list, tuple)):
        return value[0] if value else None
    return value


def _target_url(base_url: str, view: str, token: str | None = None) -> str:
    params: list[tuple[str, str]] = []
    if token:
        params.append(("pair", token))
    params.append(("view", view))
    base = base_url if base_url.endswith("/") else base_url.rstrip("/") + "/"
    return base + "?" + urlencode(params)


def _validate_request_host(requested, entries: list[dict]) -> str | None:
    if requested is None or requested == "":
        return None
    if not isinstance(requested, str):
        raise HearthError("bad_request", "That host is not one of this server's network addresses.")
    text = requested.strip()
    if not text or len(text) > 253 or any(ch in text for ch in "/\\@?#\r\n\t ") or "://" in text:
        raise HearthError("bad_request", "That host is not one of this server's network addresses.")
    cleaned = text.strip("[]").lower()
    allowed = {str(entry["host"]).lower() for entry in entries}
    if cleaned not in allowed:
        raise HearthError("bad_request", "That host is not one of this server's network addresses.")
    return cleaned


def phone_qr_payload(handler, query=None) -> dict:
    """Build the JSON payload for GET /api/phone-qr."""
    if query is None:
        query = parse_qs(urlparse(getattr(handler, "path", "") or "").query)
    bound_host, port = handler.server.server_address[:2]
    port = int(port)
    pin = getattr(handler, "pin", None) or ""
    auth_enabled = bool(pin)
    public_url = getattr(handler.server, "public_url", None)

    raw_view = _query_first(query, "view")
    if raw_view in (None, ""):
        view = DEFAULT_VIEW
    else:
        view = normalize_view(raw_view)
        if view is None:
            raise HearthError("bad_query", "Use view=meal-plan, week, shop, today, recipes, or pantry.")

    entries = detect_addresses(bound_host, port, public_url=public_url)
    requested_host = _validate_request_host(_query_first(query, "host"), entries)
    reachable, warning = reachability(bound_host, public_url)

    if requested_host:
        matching = [entry for entry in entries if str(entry["host"]).lower() == requested_host]
        if not matching:
            raise HearthError("bad_request", "That host is not one of this server's network addresses.")
        entries = matching

    pair_requested = str(_query_first(query, "pair") or "").strip().lower() in {"1", "true", "yes", "on"}
    token = None
    expires_in = None
    if pair_requested and auth_enabled:
        token = mint_pair_token(view)
        expires_in = PAIR_TTL_SECONDS

    urls = []
    for entry in entries:
        target = _target_url(entry["url"], view, token)
        urls.append(
            {
                "url": target,
                "host": entry["host"],
                "port": entry["port"],
                "kind": entry["kind"],
                "label": entry["label"],
            }
        )
    selected_url = urls[0]["url"] if urls else None

    if not urls:
        reachable = False
        warning = warning or (
            "No Wi-Fi or Tailscale address was found for this computer. "
            "Check the network, or start the server with --host 0.0.0.0."
        )

    svg = ""
    if selected_url:
        try:
            svg = qr_svg(selected_url)
        except ValueError as exc:
            raise HearthError("bad_request", "That address is too long to draw as a QR code.") from exc

    return {
        "urls": urls,
        "selected_url": selected_url,
        "view": view,
        "svg": svg,
        "lan_reachable": bool(reachable),
        "warning": warning,
        "auth_enabled": auth_enabled,
        "expires_in": expires_in,
        "pair_url": selected_url if token else None,
    }


def handle_phone_qr(handler, query=None) -> bool:
    """Mount at GET /api/phone-qr. Sends the JSON response and returns True."""
    if query is None:
        query = parse_qs(urlparse(getattr(handler, "path", "") or "").query)
    try:
        payload = phone_qr_payload(handler, query)
    except HearthError as exc:
        status = 400
        if exc.code == "bad_method":
            status = 405
        _send_json(handler, status, {"error": {"code": exc.code, "message": exc.message}})
        return True
    _send_json(handler, 200, payload)
    return True


def session_cookie_header(session_token: str) -> str:
    return (
        f"chow_pin={quote(session_token, safe='')}; HttpOnly; Path=/; SameSite=Lax; Max-Age={SESSION_TTL}"
    )


def handle_pair_exchange(handler, query=None) -> bool:
    """Exchange a single-use ?pair=<token> for the LAN session cookie and a 302.

    Returns False when the request has no pair parameter so the caller can keep
    serving the normal page.
    """
    if query is None:
        query = parse_qs(urlparse(getattr(handler, "path", "") or "").query)
    token = _query_first(query, "pair")
    if token is None or token == "":
        return False
    if getattr(handler, "command", "GET") != "GET":
        _send_json(handler, 405, {"error": {"code": "bad_method", "message": "That method is not allowed."}})
        return True
    view = consume_pair_token(str(token))
    if view is None:
        _send_json(
            handler,
            400,
            {"error": {"code": "bad_pair", "message": "This pairing link is invalid or has expired."}},
        )
        return True

    pin = getattr(handler, "pin", None) or ""
    sessions, _failures, lock = _server_state(handler)
    session_token = secrets.token_urlsafe(32)
    now = time.monotonic()
    with lock:
        for existing in [key for key, value in sessions.items() if value["expires"] <= now]:
            sessions.pop(existing, None)
        sessions[session_token] = {"pin": pin, "expires": now + SESSION_TTL}

    location = f"/?view={view}"
    body = b""
    handler.send_response(302)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Location", location)
    handler.send_header("Set-Cookie", session_cookie_header(session_token))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.end_headers()
    if body:
        handler.wfile.write(body)
    return True
