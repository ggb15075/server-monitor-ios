#!/bin/sh
# Upgrade only the route extension on an already enrolled YunShao Linux node.
# Standalone downloads use fixed helper hashes; local bundles are caller-verified.
set -eu
umask 077

TASK_SOURCE=''
TASK_STAGE=''
TASK_BASE_URL=''
TASK_SOURCE_CHECK_ONLY=0
TASK_ROUTES_SHA256='daf8049074f7b9d5e97c2026168e0c1bfad18f89a23efc12593dea9458dd9d9d'
TASK_WORKER_SHA256='2af0bf2b215cfe42a575685ae16f5743686f8c022f24aca4e681f6e2f1bba6ed'
TASK_ENROLL_SHA256='fa0eb5e594e8534820d2d27aba48e4695926f6bf74823eac4c38b6ac51af62cc'
TASK_NATIVE_SHA256='7507103892d494321ff5148312395050a3ab3eb3441acee453e3cf347c60043b'
TASK_NODEQUALITY_SHA256='edc9f74576a365499133863c022d41b3ae9f277846a0866951c7788758871f86'
TASK_ADAPTER_SHA256='2d1bd18d348dc5ac3233973cb700a9bc2380fdd84cc06e509948295b0715f4ef'
TASK_VENDOR_SHA256='5a328631d2b979f4168421140e09630bf92a89f3412021eeee9d5cd1519a3c65'
TASK_LICENSE_SHA256='8486a10c4393cee1c25392769ddd3b2d6c242d6ec7928e1414efff7dfb2f07ef'
TASK_UPSTREAM_SHA256='4862110feea6515a4e3516573143e9c0b1cb5d0759adcf9b41600edd517a41a8'
TASK_ROOT=/opt/yunshao-route
TASK_CONFIG=/opt/yunshao-agent/config.json

task_usage() {
  cat <<'USAGE'
YunShao route worker upgrade for an already enrolled Linux node, run as root.
  sh upgrade-route-worker.sh
  sh upgrade-route-worker.sh --base-url https://monitor.example/yunshao-routes/worker-v154
  sh upgrade-route-worker.sh --source-dir /path/to/server-monitor-ios [--source-check-only]

The HTTPS base URL must contain the versioned Python helpers and vendor/netquality assets.
By default it uses this node's saved panel endpoint and worker-v154 assets.
Downloaded helpers must match the fixed SHA-256 hashes in this upgrade script.
--source-dir uses an operator-verified local repository without downloading.
No registration key, node token or administrator credential is accepted.
USAGE
}
while [ "$#" -gt 0 ]; do
  case "$1" in
    --source-dir) [ "$#" -ge 2 ] || { task_usage; exit 2; }; TASK_SOURCE=$2; shift 2 ;;
    --base-url) [ "$#" -ge 2 ] || { task_usage; exit 2; }; TASK_BASE_URL=$2; shift 2 ;;
    --source-check-only) TASK_SOURCE_CHECK_ONLY=1; shift ;;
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
  if [ -z "$TASK_BASE_URL" ]; then
    TASK_BASE_URL=$(python3 - "$TASK_CONFIG" <<'PY'
import json,sys
from urllib.parse import urlsplit
value=json.load(open(sys.argv[1],encoding='utf-8')).get('endpoint','')
parts=urlsplit(value)
if parts.scheme!='https' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
    raise SystemExit('Use --base-url with the current panel HTTPS worker-v154 assets.')
print(parts.scheme+'://'+parts.netloc+'/yunshao-routes/worker-v154')
PY
)
  fi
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
  mkdir -m 700 -p "$TASK_STAGE/scripts/vendor/netquality"
  TASK_SOURCE=$TASK_STAGE
  command -v sha256sum >/dev/null
  for TASK_HELPER in detect_routes.py route_worker.py enroll_agent.py collect_ip_quality.py nodequality_report.py netquality_route.py vendor/netquality/nexttrace_route.sh vendor/netquality/LICENSE vendor/netquality/UPSTREAM.json; do
    curl --fail --location --silent --show-error --connect-timeout 15 --max-time 60 \
      --proto '=https' --proto-redir '=https' \
      "$TASK_BASE_URL/$TASK_HELPER" --output "$TASK_SOURCE/scripts/$TASK_HELPER"
  done
  printf '%s  %s\n' "$TASK_ROUTES_SHA256" "$TASK_SOURCE/scripts/detect_routes.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_WORKER_SHA256" "$TASK_SOURCE/scripts/route_worker.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_ENROLL_SHA256" "$TASK_SOURCE/scripts/enroll_agent.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_NATIVE_SHA256" "$TASK_SOURCE/scripts/collect_ip_quality.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_NODEQUALITY_SHA256" "$TASK_SOURCE/scripts/nodequality_report.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_ADAPTER_SHA256" "$TASK_SOURCE/scripts/netquality_route.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_VENDOR_SHA256" "$TASK_SOURCE/scripts/vendor/netquality/nexttrace_route.sh" | sha256sum --check
  printf '%s  %s\n' "$TASK_LICENSE_SHA256" "$TASK_SOURCE/scripts/vendor/netquality/LICENSE" | sha256sum --check
  printf '%s  %s\n' "$TASK_UPSTREAM_SHA256" "$TASK_SOURCE/scripts/vendor/netquality/UPSTREAM.json" | sha256sum --check
fi

# Complete validation and backup before changing code or service state. Keeping
# the transaction in one process also covers systemctl failures after copying.
# BEGIN YUNSHAO_UPGRADE_TRANSACTION
python3 - "$TASK_SOURCE" "$TASK_SOURCE_CHECK_ONLY" <<'PY'
import ast
from datetime import datetime, timezone
import json
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile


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


def upgrade(source, root=Path('/opt/yunshao-route'), unit_root=Path('/etc/systemd/system'),
            config=Path('/opt/yunshao-agent/config.json'), runner=subprocess.run, source_check_only=False):
    source = Path(source)
    helpers = ('detect_routes.py', 'route_worker.py', 'collect_ip_quality.py', 'nodequality_report.py',
               'netquality_route.py', 'vendor/netquality/nexttrace_route.sh',
               'vendor/netquality/LICENSE', 'vendor/netquality/UPSTREAM.json')
    units = ('yunshao-route-worker.service', 'yunshao-route.service', 'yunshao-route.timer')
    for path in (root, root / 'state', root / 'vendor', root / 'vendor/netquality', config.parent, unit_root):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError('Unexpected route upgrade directory; no services were changed.')
    for path in (config, root / 'nexttrace', *(root / name for name in helpers)):
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError('Unexpected route upgrade file; no services were changed.')
    for name, required in (
        (units[0], 'ExecStart=/usr/bin/python3 /opt/yunshao-route/route_worker.py'),
        (units[1], 'ExecStart=/usr/bin/python3 /opt/yunshao-route/detect_routes.py'),
        (units[2], 'Unit=yunshao-route.service')):
        path = unit_root / name
        if path.is_symlink() or (path.exists() and (not path.is_file() or required not in path.read_text(encoding='utf-8'))):
            raise ValueError('An unrelated route unit exists; no services were changed.')
    contents = {}
    for name in (*helpers, 'enroll_agent.py'):
        path = source / 'scripts' / name
        if path.is_symlink() or not path.is_file():
            raise ValueError('The route upgrade source bundle is incomplete.')
        content = path.read_bytes()
        if any(parent.is_symlink() for parent in path.parents if parent != source.parent):
            raise ValueError('The route upgrade source bundle is redirected.')
        if name.endswith('.py'):
            compile(content, name, 'exec')
        contents[name] = content
    try:
        provenance = json.loads(contents['vendor/netquality/UPSTREAM.json'])
        for name, key in (('nexttrace_route.sh', 'vendored_file_sha256'), ('LICENSE', 'license_sha256')):
            if hashlib.sha256(contents['vendor/netquality/' + name]).hexdigest() != provenance[key]:
                raise ValueError('changed vendor')
    except (ValueError, KeyError, TypeError):
        raise ValueError('The pinned NetQuality source bundle is invalid.') from None
    tree = ast.parse(contents['enroll_agent.py'])
    unit = next((ast.literal_eval(node.value) for node in tree.body
                 if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == 'ROUTE_WORKER_UNIT'
                         for target in node.targets)), None)
    if (not isinstance(unit, str)
            or 'ExecStart=/usr/bin/python3 /opt/yunshao-route/route_worker.py ' not in unit
            or 'ReadWritePaths=/opt/yunshao-route/state' not in unit):
        raise ValueError('The source bundle has no supported route worker unit.')
    writes = {root / name: (contents[name], 0o700 if name.endswith('.py') else 0o600) for name in helpers}
    writes[unit_root / units[0]] = (unit.encode('utf-8'), 0o644)
    if source_check_only:
        return None

    def systemctl(*arguments, check=True):
        result = runner(['systemctl', *arguments], capture_output=True, text=True,
                        encoding='utf-8', errors='replace', timeout=45, check=False)
        if check and result.returncode:
            raise RuntimeError('Route service operation failed: ' + ' '.join(arguments))
        return result

    def service_state(name):
        return {'enabled': systemctl('is-enabled', name, check=False).stdout.strip() or 'unknown',
                'active': systemctl('is-active', name, check=False).stdout.strip() in ('active', 'activating', 'reloading')}

    previous = {name: service_state(name) for name in units}
    desired = (previous[units[0]]['enabled'] == 'enabled' and previous[units[0]]['active']
               and not previous[units[1]]['active'] and not previous[units[2]]['active']
               and previous[units[2]]['enabled'] not in ('enabled', 'enabled-runtime'))
    if desired and all(path.is_file() and path.read_bytes() == content
                       and stat.S_IMODE(path.stat().st_mode) == mode
                       for path, (content, mode) in writes.items()):
        return None

    backup = root / ('upgrade-backup-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
    backup.mkdir(mode=0o700)
    # Record all related units, even though only the worker unit is replaced.
    paths = [*(root / name for name in helpers), *(unit_root / name for name in units)]
    snapshots = {}
    for path in paths:
        item = {'exists': path.exists(), 'mode': stat.S_IMODE(path.stat().st_mode) if path.exists() else None}
        if item['exists']:
            stored = Path('route') / path.relative_to(root) if path.is_relative_to(root) else Path('units') / path.name
            (backup / stored).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            replace(backup / stored, path.read_bytes(), 0o600)
            item['backup'] = str(stored)
        snapshots[path] = item
    record = {'status': 'prepared', 'services': previous,
              'files': {str(path): value for path, value in snapshots.items()}}
    replace(backup / 'upgrade-state.json', json.dumps(record, indent=2).encode('utf-8'), 0o600)

    def restore_enabled(name, state):
        current = systemctl('is-enabled', name, check=False).stdout.strip()
        target = state['enabled']
        if current == target:
            return
        if current in ('enabled', 'enabled-runtime'):
            systemctl('disable', name)
        if target in ('enabled', 'enabled-runtime'):
            systemctl('enable', *(['--runtime'] if target == 'enabled-runtime' else []), name)
        elif target in ('masked', 'masked-runtime'):
            systemctl('mask', *(['--runtime'] if target == 'masked-runtime' else []), name)

    try:
        if previous[units[2]]['enabled'] in ('enabled', 'enabled-runtime'):
            systemctl('disable', '--now', units[2])
        elif previous[units[2]]['active']:
            systemctl('stop', units[2])
        for name in units[:2]:
            if previous[name]['active']:
                systemctl('stop', name)
        state = root / 'state'
        if not state.exists():
            state.mkdir(mode=0o700)
        for directory in (root / 'vendor', root / 'vendor/netquality'):
            directory.mkdir(exist_ok=True, mode=0o700)
        for path, (content, mode) in writes.items():
            replace(path, content, mode)
        systemctl('daemon-reload')
        systemctl('enable', units[0])
        systemctl('start', units[0])
        systemctl('is-active', '--quiet', units[0])
        record['status'] = 'completed'
        replace(backup / 'upgrade-state.json', json.dumps(record, indent=2).encode('utf-8'), 0o600)
    except Exception as failure:
        rollback_errors = []
        # Stop the new worker before replacing executable modules under it.
        try:
            systemctl('stop', units[0], check=False)
        except Exception:
            rollback_errors.append('stop-worker')
        if previous[units[0]]['enabled'] not in ('enabled', 'enabled-runtime'):
            try:
                # Remove links created by this upgrade while the new unit still
                # exists, including when no worker unit existed before it.
                systemctl('disable', units[0], check=False)
            except Exception:
                rollback_errors.append('disable-new-worker')
        for path, item in snapshots.items():
            try:
                if item['exists']:
                    replace(path, (backup / item['backup']).read_bytes(), item['mode'])
                elif path in writes:
                    path.unlink(missing_ok=True)
            except Exception:
                rollback_errors.append('restore-file:' + path.name)
        try:
            systemctl('daemon-reload')
        except Exception:
            rollback_errors.append('daemon-reload')
        for name, state in previous.items():
            try:
                restore_enabled(name, state)
            except Exception:
                rollback_errors.append('restore-enable:' + name)
        for name in (units[1], units[0], units[2]):
            try:
                if previous[name]['active']:
                    systemctl('start', name)
                    systemctl('is-active', '--quiet', name)
                else:
                    systemctl('stop', name, check=False)
            except Exception:
                rollback_errors.append('restore-active:' + name)
        record.update(status='rollback_failed' if rollback_errors else 'rolled_back', rollback_errors=rollback_errors)
        try:
            replace(backup / 'upgrade-state.json', json.dumps(record, indent=2).encode('utf-8'), 0o600)
        except Exception:
            rollback_errors.append('save-rollback-record')
        if rollback_errors:
            raise RuntimeError('Route upgrade failed; rollback needs attention. Backup: ' + str(backup)) from failure
        raise RuntimeError('Route upgrade failed; previous code and route service states were restored. Backup: ' + str(backup)) from failure
    return backup


if __name__ == '__main__':
    try:
        source_check_only = len(sys.argv) > 2 and sys.argv[2] == '1'
        backup = upgrade(Path(sys.argv[1]), source_check_only=source_check_only)
    except Exception as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
    if source_check_only:
        print('YUNSHAO_ROUTE_SOURCE_CHECKED')
        raise SystemExit(0)
    print('YUNSHAO_ROUTE_WORKER_UPGRADED' if backup else 'YUNSHAO_ROUTE_WORKER_ALREADY_CURRENT')
    if backup:
        print('Upgrade backup: ' + str(backup))
    print('Route and IP quality worker ready. Agent identity, metric service, NextTrace binary and remote-control settings were preserved.')
PY
