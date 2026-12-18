"""Launch C.H.O.W. Chart and, when a display is available, a browser."""

from __future__ import annotations

import argparse
import os
import secrets
import webbrowser
from pathlib import Path

from .db import rollback_database
from .lan import advertised_host, http_url, is_loopback, lan_url, print_qr
from .qr_code import DEFAULT_VIEW, mint_pair_token
from .server import make_server


def default_home() -> Path:
    override = os.environ.get("CHOW_HOME") or os.environ.get("HEARTHWEEK_HOME")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share" / "chow-chart"


def default_port() -> int:
    raw = os.environ.get("CHOW_PORT") or os.environ.get("HEARTHWEEK_PORT") or "8766"
    try:
        port = int(raw)
    except (TypeError, ValueError):
        return 8766
    return port if 1 <= port <= 65535 else 8766


def open_server(home: Path, host: str, port: int):
    last = None
    for candidate in range(port, port + 20):
        try:
            return make_server(home, host, candidate)
        except OSError as exc:
            last = exc
    raise last


def resolve_pin(host: str, requested: str | None) -> tuple[str | None, bool]:
    """Return (pin, generated). A LAN bind always needs a PIN."""
    if requested:
        return requested, False
    if is_loopback(host):
        return None, False
    return f"{secrets.randbelow(900000) + 100000}", True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="C.H.O.W. Chart — Cooking Healthy Options Weekly.")
    parser.add_argument("--home", "--data-dir", dest="home", type=Path, default=None, help="Profile directory. Defaults to ~/.local/share/chow-chart")
    parser.add_argument("--host", default=os.environ.get("CHOW_HOST") or "0.0.0.0")
    parser.add_argument("--port", type=int, default=default_port())
    parser.add_argument("--pin", default=None, help="Require this PIN on /api/ requests. Pages stay open so a phone can pair.")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--restore", type=Path, default=None, help="Replace the profile database with this backup, then serve.")
    parser.add_argument("--rollback", action="store_true", help="Put the newest automatic pre-migration backup back before serving.")
    parser.add_argument("--rollback-backup", type=Path, default=None, help="Put this specific pre-migration backup back before serving.")
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    home = args.home or default_home()
    if args.rollback or args.rollback_backup:
        try:
            chosen = rollback_database(home / "chow-chart.db", args.rollback_backup)
        except (OSError, ValueError) as exc:
            print(f"Could not roll back the profile: {exc}")
            raise SystemExit(2) from exc
        print(f"Restored pre-migration backup: {chosen}")
    server = open_server(home, args.host, args.port)
    pin, generated_pin = resolve_pin(args.host, args.pin)
    if pin:
        server.RequestHandlerClass.pin = pin
    if args.restore:
        try:
            data = args.restore.read_bytes()
        except OSError as exc:
            print(f"Could not read the backup file: {exc}")
            server.server_close()
            server.hearth.close()
            raise SystemExit(2) from exc
        try:
            server.hearth.restore_bytes(data)
        except Exception as exc:  # noqa: BLE001 — report a bad backup and stop cleanly
            print(f"Could not restore that backup: {exc}")
            server.server_close()
            server.hearth.close()
            raise SystemExit(2) from exc
    bound = server.server_address[1]
    url = http_url("127.0.0.1", bound) if is_loopback(args.host) or args.host.strip("[]") in {"0.0.0.0", "::", ""} else http_url(args.host, bound)
    print(f"C.H.O.W. Chart is at {url}")
    if generated_pin:
        print(f"Phone pairing PIN for this launch: {pin}")
    if not is_loopback(args.host) or pin:
        phone_host = advertised_host(args.host, pin_required=bool(pin))
        if not is_loopback(phone_host):
            print_qr(lan_url(args.host, bound, pin_required=bool(pin)))
    if bound != args.port:
        print(f"Port {args.port} was busy. Using {bound}.")
    print(f"Profile: {home}")
    if not args.no_browser and os.environ.get("DISPLAY"):
        # A generated PIN pairs this computer's browser once, without typing.
        open_url = f"{url}?pair={mint_pair_token(DEFAULT_VIEW)}" if generated_pin else url
        webbrowser.open(open_url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
        server.hearth.close()


if __name__ == "__main__":
    main()
