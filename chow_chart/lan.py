"""Optional LAN pairing. Off unless a PIN is set or the bind address is not loopback."""

from __future__ import annotations

import ipaddress
import json
import secrets
import socket
import threading
import time
from collections import deque
from hmac import compare_digest
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

_ECC = (0, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18)
_BLOCKS = (0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4)


def is_loopback(host: str) -> bool:
    name = host.strip("[]").lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def is_wildcard(host: str) -> bool:
    return host.strip("[]").strip().lower() in {"", "0.0.0.0", "::"}


def local_network_ip() -> str | None:
    """Best-effort LAN address for this computer. No packets are sent."""
    for target in (("8.8.8.8", 80), ("192.0.2.1", 80)):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(target)
            address = probe.getsockname()[0]
        except OSError:
            continue
        finally:
            probe.close()
        if _usable_lan_ip(address):
            return address
    try:
        rows = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        rows = []
    candidates = []
    for row in rows:
        address = row[4][0]
        if _usable_lan_ip(address):
            candidates.append(address)
    if not candidates:
        return None
    candidates.sort(key=lambda value: (not ipaddress.ip_address(value).is_private, value))
    return candidates[0]


def _usable_lan_ip(address: str) -> bool:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    return not (parsed.is_loopback or parsed.is_link_local or parsed.is_unspecified or parsed.is_multicast)


def http_url(host: str, port: int) -> str:
    shown = host.strip()
    if shown.startswith("[") and shown.endswith("]"):
        body = shown
    elif ":" in shown:
        body = f"[{shown}]"
    else:
        body = shown
    return f"http://{body}:{port}/"


def admit(handler) -> bool:
    """Handle LAN routes and an optional PIN. Return False when the response is finished."""
    path = _request_path(handler)
    pin = getattr(handler, "pin", None) or ""
    host, port = handler.server.server_address[:2]
    if path in {"/", "/index.html"}:
        from .qr_code import handle_pair_exchange

        if handle_pair_exchange(handler):
            return False
        if _lan_mode(host, pin):
            _send_index(handler)
            return False
    if path == "/api/lan" and handler.command == "GET":
        if not _allowed(handler, pin):
            return False
        _send_json(handler, 200, lan_status(host, port, bool(pin)))
        return False
    if path == "/api/lan/qr" and handler.command == "GET":
        if not _allowed(handler, pin):
            return False
        url = lan_url(host, port, pin_required=bool(pin))
        _send_bytes(handler, 200, qr_svg(url).encode("utf-8"), "image/svg+xml")
        return False
    if path == "/api/auth" and handler.command == "POST":
        _post_auth(handler, pin)
        return False
    if pin and (_is_api(path) or path.startswith("/media/")) and not _cookie_matches(handler, pin):
        _unauthorized(handler)
        return False
    return True


def advertised_host(host: str, *, pin_required: bool = False) -> str:
    """Return an address a phone on the same network can reach."""
    shown = host.strip().strip("[]")
    if is_wildcard(shown):
        return local_network_ip() or "127.0.0.1"
    if is_loopback(shown):
        if pin_required:
            return local_network_ip() or shown
        return shown
    return shown


def lan_url(host: str, port: int, *, pin_required: bool = False) -> str:
    return http_url(advertised_host(host, pin_required=pin_required), port)


def lan_status(host: str, port: int, pin_required: bool) -> dict:
    # A desktop on loopback with --pin still needs the pairing panel to show
    # a phone URL. Without a PIN, loopback stays quiet.
    enabled = pin_required or not is_loopback(host)
    url = lan_url(host, port, pin_required=pin_required) if enabled else http_url(host, port)
    return {"enabled": enabled, "url": url, "pin_required": pin_required, "qr": "/api/lan/qr"}


def print_qr(url: str) -> None:
    print("Open on a phone on this network:")
    print(url)
    try:
        print(ascii_qr(encode_qr(url)))
    except ValueError:
        print("----")
        print(url)
        print("----")


def _lan_mode(host: str, pin: str) -> bool:
    return bool(pin) or not is_loopback(host)


def _is_api(path: str) -> bool:
    return path == "/api" or path.startswith("/api/")


def _request_path(handler) -> str:
    decoded = urlparse(handler.path).path
    for _ in range(5):
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    return decoded


def _allowed(handler, pin: str) -> bool:
    if pin and not _cookie_matches(handler, pin):
        _unauthorized(handler)
        return False
    return True


SESSION_TTL = 12 * 60 * 60
AUTH_WINDOW = 60.0
AUTH_MAX_FAILURES = 5


def _server_state(handler) -> tuple[dict, dict, threading.Lock]:
    server = handler.server
    lock = getattr(server, "_chow_lock", None)
    if lock is None:
        lock = threading.Lock()
        server._chow_lock = lock
    sessions = getattr(server, "_chow_sessions", None)
    if sessions is None:
        sessions = {}
        server._chow_sessions = sessions
    failures = getattr(server, "_chow_failures", None)
    if failures is None:
        failures = {}
        server._chow_failures = failures
    return sessions, failures, lock


def _cookie_token(handler) -> str | None:
    raw = handler.headers.get("Cookie") or ""
    for part in raw.split(";"):
        name, _, value = part.strip().partition("=")
        if name == "chow_pin":
            return unquote(value)
    return None


def _cookie_matches(handler, pin: str) -> bool:
    token = _cookie_token(handler)
    if not token:
        return False
    sessions, _failures, lock = _server_state(handler)
    now = time.monotonic()
    with lock:
        entry = sessions.get(token)
        if not entry:
            return False
        if entry["expires"] <= now:
            sessions.pop(token, None)
            return False
        return compare_digest(entry["pin"].encode(), pin.encode())


def _client_key(handler) -> str:
    try:
        return str(handler.client_address[0])
    except (AttributeError, IndexError, TypeError):
        return "unknown"


def _too_many_attempts(handler) -> bool:
    _sessions, failures, lock = _server_state(handler)
    now = time.monotonic()
    with lock:
        bucket = failures.setdefault(_client_key(handler), deque())
        while bucket and now - bucket[0] > AUTH_WINDOW:
            bucket.popleft()
        return len(bucket) >= AUTH_MAX_FAILURES


def _record_failure(handler) -> None:
    _sessions, failures, lock = _server_state(handler)
    with lock:
        failures.setdefault(_client_key(handler), deque()).append(time.monotonic())


def _clear_failures(handler) -> None:
    _sessions, failures, lock = _server_state(handler)
    with lock:
        failures.pop(_client_key(handler), None)


def _post_auth(handler, pin: str) -> None:
    if not pin:
        _send_json(handler, 404, {"error": {"code": "bad_path", "message": "That action does not exist."}})
        return
    if _too_many_attempts(handler):
        _send_json(
            handler,
            429,
            {"error": {"code": "rate_limited", "message": "Too many PIN attempts. Wait a minute and try again."}},
            {"Retry-After": str(int(AUTH_WINDOW))},
        )
        return
    supplied = _read_pin(handler)
    if supplied is None or not compare_digest(supplied.encode(), pin.encode()):
        _record_failure(handler)
        _unauthorized(handler)
        return
    _clear_failures(handler)
    token = secrets.token_urlsafe(32)
    sessions, _failures, lock = _server_state(handler)
    now = time.monotonic()
    with lock:
        # Drop expired sessions before adding the new one.
        for existing in [key for key, value in sessions.items() if value["expires"] <= now]:
            sessions.pop(existing, None)
        sessions[token] = {"pin": pin, "expires": now + SESSION_TTL}
    _send_json(
        handler,
        200,
        {"ok": True},
        {"Set-Cookie": f"chow_pin={quote(token, safe='')}; HttpOnly; Path=/; SameSite=Lax; Max-Age={SESSION_TTL}"},
    )


def _read_pin(handler) -> str | None:
    raw_length = handler.headers.get("Content-Length") or "0"
    try:
        length = int(raw_length)
    except ValueError:
        return None
    if length < 0 or length > 8192:
        return None
    raw = handler.rfile.read(length) if length else b""
    if not raw:
        return ""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    pin = data.get("pin", "")
    return pin if isinstance(pin, str) else None


def _unauthorized(handler) -> None:
    _send_json(handler, 401, {"error": {"code": "auth", "message": "That PIN does not match."}})


def _send_index(handler) -> None:
    from .server import WEB

    html = (WEB / "index.html").read_text(encoding="utf-8")
    html = html.replace('name="chow-lan" content="0"', 'name="chow-lan" content="1"', 1)
    _send_bytes(handler, 200, html.encode("utf-8"), "text/html; charset=utf-8")


def _send_json(handler, status: int, payload: dict, extra: dict | None = None) -> None:
    _send_bytes(handler, status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8", extra)


def _send_bytes(handler, status: int, data: bytes, content_type: str, extra: dict | None = None) -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    for key, value in (extra or {}).items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(data)


def ascii_qr(modules: list[list[bool]]) -> str:
    quiet = 4
    dark, light = "##", "  "
    blank = light * (len(modules) + quiet * 2)
    lines = [blank] * quiet
    for row in modules:
        lines.append(light * quiet + "".join(dark if cell else light for cell in row) + light * quiet)
    lines.extend([blank] * quiet)
    return "\n".join(lines)


def qr_svg(text: str) -> str:
    modules = encode_qr(text)
    quiet = 4
    span = len(modules) + quiet * 2
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {span} {span}" shape-rendering="crispEdges">',
        f'<rect width="{span}" height="{span}" fill="#fbf6ee"/>',
    ]
    for y, row in enumerate(modules):
        for x, dark in enumerate(row):
            if dark:
                parts.append(f'<rect x="{x + quiet}" y="{y + quiet}" width="1" height="1" fill="#2c261f"/>')
    parts.append("</svg>")
    return "".join(parts)


def encode_qr(text: str) -> list[list[bool]]:
    version, data = _pack_bytes(text.encode("utf-8"))
    size = version * 4 + 17
    modules = [[False] * size for _ in range(size)]
    function = [[False] * size for _ in range(size)]
    _draw_function(modules, function, size, version)
    _draw_codewords(modules, function, _interleave(version, data))
    _mask(modules, function)
    return modules


def _pack_bytes(payload: bytes) -> tuple[int, bytes]:
    version = 0
    ccbits = 8
    capacity = 0
    for candidate in range(1, 11):
        ccbits = 8 if candidate <= 9 else 16
        capacity = _data_codewords(candidate) * 8
        if 4 + ccbits + 8 * len(payload) <= capacity:
            version = candidate
            break
    if not version:
        raise ValueError("That address is too long to draw as a QR code.")
    bits: list[int] = []

    def append(value: int, count: int) -> None:
        for shift in range(count - 1, -1, -1):
            bits.append((value >> shift) & 1)

    append(0x4, 4)
    append(len(payload), ccbits)
    for byte in payload:
        append(byte, 8)
    append(0, min(4, capacity - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    pad = 0xEC
    while len(bits) < capacity:
        append(pad, 8)
        pad = 0x11 if pad == 0xEC else 0xEC
    out = bytearray()
    for start in range(0, len(bits), 8):
        byte = 0
        for bit in bits[start : start + 8]:
            byte = (byte << 1) | bit
        out.append(byte)
    return version, bytes(out)


def _raw_modules(version: int) -> int:
    result = (16 * version + 128) * version + 64
    if version >= 2:
        count = version // 7 + 2
        result -= (25 * count - 10) * count - 55
    if version >= 7:
        result -= 36
    return result


def _data_codewords(version: int) -> int:
    return _raw_modules(version) // 8 - _ECC[version] * _BLOCKS[version]


def _gf_mul(left: int, right: int) -> int:
    product = 0
    for shift in range(7, -1, -1):
        product = (product << 1) ^ ((product >> 7) * 0x11D)
        product ^= ((right >> shift) & 1) * left
    return product


def _rs_divisor(degree: int) -> bytes:
    result = bytearray([0] * (degree - 1) + [1])
    root = 1
    for _ in range(degree):
        for index in range(degree):
            result[index] = _gf_mul(result[index], root)
            if index + 1 < degree:
                result[index] ^= result[index + 1]
        root = _gf_mul(root, 0x02)
    return bytes(result)


def _rs_remainder(data: bytes, divisor: bytes) -> bytes:
    result = bytearray([0] * len(divisor))
    for byte in data:
        factor = byte ^ result.pop(0)
        result.append(0)
        for index, coef in enumerate(divisor):
            result[index] ^= _gf_mul(coef, factor)
    return bytes(result)


def _interleave(version: int, data: bytes) -> bytes:
    blocks = _BLOCKS[version]
    ecc_len = _ECC[version]
    raw = _raw_modules(version) // 8
    short_count = blocks - raw % blocks
    short_len = raw // blocks
    divisor = _rs_divisor(ecc_len)
    parts: list[bytearray] = []
    cursor = 0
    for index in range(blocks):
        take = short_len - ecc_len + (0 if index < short_count else 1)
        chunk = bytearray(data[cursor : cursor + take])
        cursor += take
        remainder = bytearray(_rs_remainder(bytes(chunk), divisor))
        if index < short_count:
            chunk.append(0)
        parts.append(chunk + remainder)
    out = bytearray()
    for index in range(len(parts[0])):
        for block_index, block in enumerate(parts):
            if index != short_len - ecc_len or block_index >= short_count:
                out.append(block[index])
    return bytes(out)


def _set(modules, function, x: int, y: int, dark: bool) -> None:
    if 0 <= x < len(modules) and 0 <= y < len(modules):
        modules[y][x] = dark
        function[y][x] = True


def _draw_function(modules, function, size: int, version: int) -> None:
    for index in range(size):
        _set(modules, function, 6, index, index % 2 == 0)
        _set(modules, function, index, 6, index % 2 == 0)
    for x, y in ((3, 3), (size - 4, 3), (3, size - 4)):
        _draw_finder(modules, function, x, y)
    positions = _alignment_positions(version, size)
    skip = {(0, 0), (0, len(positions) - 1), (len(positions) - 1, 0)}
    for i, x in enumerate(positions):
        for j, y in enumerate(positions):
            if (i, j) not in skip:
                _draw_alignment(modules, function, x, y)
    _draw_format(modules, function, size, 0)
    _draw_version(modules, function, size, version)


def _draw_finder(modules, function, x: int, y: int) -> None:
    for dy in range(-4, 5):
        for dx in range(-4, 5):
            _set(modules, function, x + dx, y + dy, max(abs(dx), abs(dy)) not in (2, 4))


def _draw_alignment(modules, function, x: int, y: int) -> None:
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            _set(modules, function, x + dx, y + dy, max(abs(dx), abs(dy)) != 1)


def _alignment_positions(version: int, size: int) -> list[int]:
    if version == 1:
        return []
    count = version // 7 + 2
    step = (version * 8 + count * 3 + 5) // (count * 4 - 4) * 2
    spots = [(size - 7 - index * step) for index in range(count - 1)] + [6]
    return list(reversed(spots))


def _format_bits(mask: int) -> int:
    data = (1 << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return (data << 10 | rem) ^ 0x5412


def _draw_format(modules, function, size: int, mask: int) -> None:
    bits = _format_bits(mask)
    for index in range(6):
        _set(modules, function, 8, index, _bit(bits, index))
    _set(modules, function, 8, 7, _bit(bits, 6))
    _set(modules, function, 8, 8, _bit(bits, 7))
    _set(modules, function, 7, 8, _bit(bits, 8))
    for index in range(9, 15):
        _set(modules, function, 14 - index, 8, _bit(bits, index))
    for index in range(8):
        _set(modules, function, size - 1 - index, 8, _bit(bits, index))
    for index in range(8, 15):
        _set(modules, function, 8, size - 15 + index, _bit(bits, index))
    _set(modules, function, 8, size - 8, True)


def _draw_version(modules, function, size: int, version: int) -> None:
    if version < 7:
        return
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    bits = version << 12 | rem
    for index in range(18):
        bit = _bit(bits, index)
        a = size - 11 + index % 3
        b = index // 3
        _set(modules, function, a, b, bit)
        _set(modules, function, b, a, bit)


def _bit(value: int, index: int) -> bool:
    return ((value >> index) & 1) == 1


def _draw_codewords(modules, function, data: bytes) -> None:
    size = len(modules)
    bit_index = 0
    for right in range(size - 1, 0, -2):
        if right <= 6:
            right -= 1
        for vert in range(size):
            for offset in range(2):
                x = right - offset
                upward = (right + 1) & 2 == 0
                y = (size - 1 - vert) if upward else vert
                if not function[y][x] and bit_index < len(data) * 8:
                    modules[y][x] = _bit(data[bit_index >> 3], 7 - (bit_index & 7))
                    bit_index += 1


def _mask(modules, function) -> None:
    size = len(modules)
    for y in range(size):
        for x in range(size):
            if not function[y][x] and (x + y) % 2 == 0:
                modules[y][x] = not modules[y][x]
