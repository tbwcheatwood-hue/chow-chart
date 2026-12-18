#!/bin/sh
# User-level launcher, application menu entry, and Desktop shortcut.
# Does not install system packages.
set -eu
USER_SERVICE=0
PIP_MODE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --user-service) USER_SERVICE=1 ;;
    --pip) PIP_MODE=1 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIN="${HOME}/.local/bin"
APPS="${HOME}/.local/share/applications"
ICONS="${HOME}/.local/share/icons/hicolor/scalable/apps"
DESKTOP="${HOME}/Desktop"
mkdir -p "$BIN" "$APPS" "$ICONS"
cp "$ROOT/web/favicon.svg" "$ICONS/chow-chart.svg"
if [ "$PIP_MODE" -eq 1 ]; then
  if [ ! -x "$BIN/chow-chart" ]; then
    PIP_CMD="$(command -v chow-chart 2>/dev/null || true)"
    if [ -z "$PIP_CMD" ]; then
      echo "No pip-installed chow-chart command was found. Run: python3 -m pip install --user ." >&2
      exit 1
    fi
    cat > "$BIN/chow-chart" << EOF
#!/bin/sh
exec "$PIP_CMD" "\$@"
EOF
    chmod 755 "$BIN/chow-chart"
  fi
else
  chmod 755 "$ROOT/Launch-CHOW-Chart.sh"
  cat > "$BIN/chow-chart" << EOF
#!/bin/sh
exec "$ROOT/Launch-CHOW-Chart.sh" "\$@"
EOF
  chmod 755 "$BIN/chow-chart"
fi

write_desktop() {
  cat > "$1" << EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=C.H.O.W. Chart
GenericName=Cooking Healthy Options Weekly
Comment=Plan the week from the groceries you already bought
Exec="$BIN/chow-chart"
Icon=$ICONS/chow-chart.svg
Terminal=false
Categories=Utility;Food;
StartupNotify=true
EOF
}

write_desktop "$APPS/chow-chart.desktop"
chmod 644 "$APPS/chow-chart.desktop"

if [ -d "$DESKTOP" ]; then
  write_desktop "$DESKTOP/CHOW-Chart.desktop"
  chmod 755 "$DESKTOP/CHOW-Chart.desktop"
  if command -v gio >/dev/null 2>&1; then
    gio set "$DESKTOP/CHOW-Chart.desktop" metadata::trusted true 2>/dev/null || true
  fi
fi

rm -f "$BIN/hearthweek" "$APPS/hearthweek.desktop" "$DESKTOP/hearthweek.desktop"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPS" >/dev/null 2>&1 || true
fi

if [ "$USER_SERVICE" -eq 1 ]; then
  if ! command -v systemctl >/dev/null 2>&1; then
    echo "systemd is not available; the launcher is installed without a user service." >&2
    exit 1
  fi
  UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  mkdir -p "$UNIT_DIR"
  cp "$ROOT/packaging/chow-chart.service" "$UNIT_DIR/chow-chart.service"
  systemctl --user daemon-reload
  systemctl --user enable --now chow-chart.service
  echo "User service: $UNIT_DIR/chow-chart.service"
fi

echo "Launcher: $BIN/chow-chart"
echo "Menu entry: $APPS/chow-chart.desktop"
if [ -d "$DESKTOP" ]; then
  echo "Desktop shortcut: $DESKTOP/CHOW-Chart.desktop"
fi
