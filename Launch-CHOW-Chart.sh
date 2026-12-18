#!/bin/sh
# C.H.O.W. Chart — Cooking Healthy Options Weekly.
# Profile: ~/.local/share/chow-chart
set -eu
cd "$(dirname "$0")" || exit 1
export PYTHONPATH="$(pwd)${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m chow_chart "$@"
