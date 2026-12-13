#!/bin/sh
# Run from a downloaded/checked-out source tree as root after installing Komari Agent.
set -eu
umask 077
TASK_SOURCE=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
# Compatibility entry point. The old independent detector is retired.
exec sh "$TASK_SOURCE/deploy/upgrade-route-worker.sh" --source-dir "$TASK_SOURCE"
