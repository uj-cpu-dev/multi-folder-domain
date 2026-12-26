#!/usr/bin/env bash
# Kept so the old command still works. The real thing is run_local.py,
# which is the same on Windows, macOS and Linux — bash was quietly
# rewriting the volume path on Windows, so there is only one
# implementation now, and this hands straight over to it.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
for py in python3 python py; do
    if command -v "$py" >/dev/null 2>&1; then
        exec "$py" "$HERE/run_local.py" "$@"
    fi
done
echo "Stopped: no python3 on PATH, and it is needed to run this." >&2
echo "  macOS   brew install python" >&2
echo "  Linux   your package manager" >&2
exit 1
