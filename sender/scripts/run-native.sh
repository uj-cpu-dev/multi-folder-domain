#!/usr/bin/env bash
# Run the sender straight on this machine - no container.
#
#   scripts/run-native.sh            start it, and prove it works
#   scripts/run-native.sh stop       stop it
#
# Everything is in scripts/run_local.py; this only finds a Python.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

for py in python3 python py; do
  if command -v "$py" >/dev/null 2>&1; then
    exec "$py" "$HERE/run_local.py" native "$@"
  fi
done

echo
echo "  No python3 on PATH."
echo "    macOS   brew install python"
echo "    Linux   sudo apt install python3 python3-venv"
echo
exit 1
