#!/bin/sh
# Upgrade only the route extension on an already enrolled YunShao Linux node.
# Standalone downloads use fixed helper hashes; local bundles are caller-verified.
set -eu
umask 077

TASK_SOURCE=''
TASK_STAGE=''
TASK_BASE_URL='https://raw.githubusercontent.com/ggb15075/server-monitor-ios/route-web-v1.3.0/scripts'
TASK_ROUTES_SHA256='32fc6c3542973af818fdd0d9350624fa2f7ad1de02754a3ba5ea4dadac79cba0'
TASK_WORKER_SHA256='c5071c04734d8a1c2ac42c94967d1f70ddd3882bff7131d86388b4e0e68851fb'
TASK_ENROLL_SHA256='0fd00aa7aa7c9d12b6119ac0c3ec680293ef783ae2c003ff1cdf1e189579b5a6'
TASK_ROOT=/opt/yunshao-route
TASK_CONFIG=/opt/yunshao-agent/config.json

task_usage() {
  cat <<'USAGE'
YunShao route worker upgrade for an already enrolled Linux node, run as root.
  sh upgrade-route-worker.sh
  sh upgrade-route-worker.sh --base-url https://monitor.example/assets/worker-v130
  sh upgrade-route-worker.sh --source-dir /path/to/server-monitor-ios

The HTTPS base URL must contain the three versioned Python helpers directly.
Downloaded helpers must match the fixed SHA-256 hashes in this upgrade script.
--source-dir uses an operator-verified local repository without downloading.
No registration key, node token or administrator credential is accepted.
USAGE
}
while [ "$#" -gt 0 ]; do
  case "$1" in
    --source-dir) [ "$#" -ge 2 ] || { task_usage; exit 2; }; TASK_SOURCE=$2; shift 2 ;;
    --base-url) [ "$#" -ge 2 ] || { task_usage; exit 2; }; TASK_BASE_URL=$2; shift 2 ;;
    --help|-h) task_usage; exit 0 ;;
    *) task_usage >&2; exit 2 ;;
  esac
done

test "$(id -u)" = 0 || { echo 'Run this route upgrade as root.' >&2; exit 1; }
test "$(uname -s)" = Linux || { echo 'This route upgrade needs Linux.' >&2; exit 1; }
command -v python3 >/dev/null
command -v curl >/dev/null
command -v systemctl >/dev/null
test -r "$TASK_CONFIG" || { echo 'An existing YunShao Agent config is required; no registration was attempted.' >&2; exit 1; }
test -x "$TASK_ROOT/nexttrace" || { echo 'An existing NextTrace installation is required.' >&2; exit 1; }

if [ -n "$TASK_SOURCE" ]; then
  TASK_SOURCE=$(CDPATH= cd -- "$TASK_SOURCE" && pwd)
else
  TASK_BASE_URL=$(python3 - "$TASK_BASE_URL" <<'PY'
import sys
from urllib.parse import urlsplit, urlunsplit
value = sys.argv[1]
try:
    parts = urlsplit(value)
    port = parts.port
except ValueError:
    raise SystemExit('Invalid HTTPS helper base URL.')
if (parts.scheme != 'https' or not parts.hostname or parts.username is not None
        or parts.password is not None or parts.query or parts.fragment or port == 0
        or any(ord(character) < 33 or ord(character) == 127 for character in value)):
    raise SystemExit('Use a plain HTTPS helper base URL without credentials, query or fragment.')
print(urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip('/'), '', '')))
PY
)
  TASK_STAGE=$(mktemp -d /tmp/yunshao-route-upgrade.XXXXXX)
  trap 'if [ -n "$TASK_STAGE" ]; then rm -rf -- "$TASK_STAGE"; fi' EXIT HUP INT TERM
  mkdir -m 700 "$TASK_STAGE/scripts"
  TASK_SOURCE=$TASK_STAGE
  command -v sha256sum >/dev/null
  for TASK_HELPER in detect_routes.py route_worker.py enroll_agent.py; do
    curl --fail --location --silent --show-error --connect-timeout 15 --max-time 60 \
      --proto '=https' --proto-redir '=https' \
      "$TASK_BASE_URL/$TASK_HELPER" --output "$TASK_SOURCE/scripts/$TASK_HELPER"
  done
  printf '%s  %s\n' "$TASK_ROUTES_SHA256" "$TASK_SOURCE/scripts/detect_routes.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_WORKER_SHA256" "$TASK_SOURCE/scripts/route_worker.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_ENROLL_SHA256" "$TASK_SOURCE/scripts/enroll_agent.py" | sha256sum --check
fi

# Validate every source, destination and existing unit before stopping anything.
# Read the literal unit from enrollment so both installation paths stay aligned.
python3 - "$TASK_SOURCE" <<'PY'
import ast
from pathlib import Path
import sys

source = Path(sys.argv[1])
root = Path('/opt/yunshao-route')
config = Path('/opt/yunshao-agent/config.json')
unit_root = Path('/etc/systemd/system')
for path in (root, root / 'state', config.parent):
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise SystemExit('Unexpected route upgrade directory; no services were changed.')
for path in (config, root / 'nexttrace', root / 'detect_routes.py', root / 'route_worker.py'):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise SystemExit('Unexpected route upgrade file; no services were changed.')
for name, required in (
    ('yunshao-route-worker.service', 'ExecStart=/usr/bin/python3 /opt/yunshao-route/route_worker.py'),
    ('yunshao-route.service', 'ExecStart=/usr/bin/python3 /opt/yunshao-route/detect_routes.py'),
    ('yunshao-route.timer', 'Unit=yunshao-route.service')):
    unit = unit_root / name
    if unit.is_symlink() or (unit.exists() and required not in unit.read_text(encoding='utf-8')):
        raise SystemExit('An unrelated route unit exists; no services were changed.')
for name in ('detect_routes.py', 'route_worker.py', 'enroll_agent.py'):
    content = (source / 'scripts' / name).read_text(encoding='utf-8')
    compile(content, name, 'exec')
tree = ast.parse((source / 'scripts/enroll_agent.py').read_text(encoding='utf-8'))
unit = next((ast.literal_eval(node.value) for node in tree.body
             if isinstance(node, ast.Assign)
             and any(isinstance(target, ast.Name) and target.id == 'ROUTE_WORKER_UNIT'
                     for target in node.targets)), None)
if (not isinstance(unit, str)
        or 'ExecStart=/usr/bin/python3 /opt/yunshao-route/route_worker.py ' not in unit
        or 'ReadWritePaths=/opt/yunshao-route/state' not in unit):
    raise SystemExit('The source bundle has no supported route worker unit.')
PY

systemctl disable --now yunshao-route.timer 2>/dev/null || true
systemctl stop yunshao-route.service 2>/dev/null || true
systemctl stop yunshao-route-worker.service 2>/dev/null || true

python3 - "$TASK_SOURCE" <<'PY'
import ast
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import sys
import tempfile

source = Path(sys.argv[1])
root = Path('/opt/yunshao-route')
unit_path = Path('/etc/systemd/system/yunshao-route-worker.service')
tree = ast.parse((source / 'scripts/enroll_agent.py').read_text(encoding='utf-8'))
unit = next(ast.literal_eval(node.value) for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == 'ROUTE_WORKER_UNIT'
                    for target in node.targets))
state = root / 'state'
state.mkdir(mode=0o700, exist_ok=True)
state.chmod(0o700)
backup = root / ('upgrade-backup-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
backup.mkdir(mode=0o700)
for existing in (root / 'detect_routes.py', root / 'route_worker.py', unit_path):
    if existing.exists():
        shutil.copyfile(existing, backup / existing.name)
        (backup / existing.name).chmod(0o600)
def replace(path, content, mode):
    descriptor, name = tempfile.mkstemp(prefix='.route-upgrade-', dir=str(path.parent))
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
replace(root / 'detect_routes.py', (source / 'scripts/detect_routes.py').read_bytes(), 0o700)
replace(root / 'route_worker.py', (source / 'scripts/route_worker.py').read_bytes(), 0o700)
replace(unit_path, unit.encode('utf-8'), 0o644)
PY

systemctl daemon-reload
systemctl enable yunshao-route-worker.service
systemctl start yunshao-route-worker.service
systemctl is-active --quiet yunshao-route-worker.service
echo YUNSHAO_ROUTE_WORKER_UPGRADED
echo 'Route worker ready. Agent identity, metric service, NextTrace binary and remote-control settings were preserved.'
