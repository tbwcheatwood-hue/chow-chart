"""Launch C.H.O.W. Chart and, when a display is available, a browser."""

from __future__ import annotations

import argparse
import os
import webbrowser
from pathlib import Path

from .db import rollback_database
from .lan import advertised_host, http_url, is_loopback, lan_url, print_qr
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


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="C.H.O.W. Chart — Cooking Healthy Options Weekly.")
    parser.add_argument("--home", "--data-dir", dest="home", type=Path, default=None, help="Profile directory. Defaults to ~/.local/share/chow-chart")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=default_port())
    parser.add_argument("--pin", default=None, help="Require this PIN on /api/ requests. Pages stay open so a phone can pair.")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--restore", type=Path, default=None, help="Replace the profile database with this backup, then serve.")
    parser.add_argument("--rollback", action="store_true", help="Put the newest automatic pre-migration backup back before serving.")
    parser.add_argument("--rollback-backup", type=Path, default=None, help="Put this specific pre-migration backup back before serving.")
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
    if args.pin:
        server.RequestHandlerClass.pin = args.pin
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
    if not is_loopback(args.host) or args.pin:
        phone_host = advertised_host(args.host, pin_required=bool(args.pin))
        if not is_loopback(phone_host):
            print_qr(lan_url(args.host, bound, pin_required=bool(args.pin)))
    if bound != args.port:
        print(f"Port {args.port} was busy. Using {bound}.")
    print(f"Profile: {home}")
    if not args.no_browser and os.environ.get("DISPLAY"):
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
        server.hearth.close()


if __name__ == "__main__":
    main()
