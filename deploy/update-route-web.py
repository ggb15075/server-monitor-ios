#!/usr/bin/env python3
"""Upgrade an existing YunShao Komari VPS panel with the route job manager.

Run as root from a reviewed source tree. This script keeps a private backup,
reuses existing local credentials, and never changes metric-agent settings.
"""
from datetime import datetime, timezone
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import stat


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True)


def write(path, value, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.route-update.tmp')
    temporary.write_bytes(value if isinstance(value, bytes) else value.encode('utf8'))
    temporary.chmod(mode)
    temporary.replace(path)


HUB_MODULES = ('route_hub.py', 'route_jobs.py', 'ip_quality.py', 'native_quality.py', 'tcpquality_report.py',
               'traffic_ledger.py', 'traffic_admin.py')
WORKER_MODULES = ('route_worker.py', 'enroll_agent.py', 'collect_ip_quality.py',
                  'nodequality_report.py', 'tcpquality_report.py')


def upgrade_caddy(old):
    """Adjust the old 2 MB limit only for the authenticated full report path."""
    if 'handle /api/yunshao/routes {' in old:
        old = old.replace('handle /api/yunshao/routes {',
            '@yunshao_routes path /api/yunshao/routes /api/yunshao/routes/*\n    handle @yunshao_routes {', 1)
    if 'handle @yunshao_routes {' not in old:
        raise ValueError('Unrecognized existing Caddy route-hub configuration')
    pattern = (r'(?m)(^[ \t]*handle @yunshao_routes \{\s*\n)([ \t]*)'
               r'request_body\s*\{\s*max_size\s+2MB\s*\}')
    def replace(match):
        prefix, indent = match.groups()
        return prefix + indent + ('@yunshao_small_requests not path /api/yunshao/routes/nodequality/report\n'
            + indent + 'request_body @yunshao_small_requests {\n'
            + indent + '    max_size 2MB\n' + indent + '}\n'
            + indent + 'request_body /api/yunshao/routes/nodequality/report {\n'
            + indent + '    max_size 33554432\n' + indent + '}')
    return re.sub(pattern, replace, old, count=1)


def install_files(files, caddy, backup):
    """Replace only the reviewed files and restore them on service failure."""
    previous = {}
    for path in files:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError('Unexpected installation path: ' + path.name)
        previous[path] = (path.read_bytes(), stat.S_IMODE(path.stat().st_mode)) if path.exists() else None
    hub = 'yunshao-route-hub.service'
    written = []
    run('systemctl', 'stop', hub)
    try:
        for path, (data, mode) in files.items():
            write(path, data, mode)
            written.append(path)
        run('systemctl', 'daemon-reload')
        run('systemctl', 'start', hub)
        run('systemctl', 'is-active', '--quiet', hub)
        if caddy in files:
            run('systemctl', 'reload', 'caddy')
    except Exception as failure:
        try:
            run('systemctl', 'stop', hub)
            for path in reversed(written):
                if previous[path] is None:
                    path.unlink(missing_ok=True)
                else:
                    write(path, *previous[path])
            run('systemctl', 'daemon-reload')
            run('systemctl', 'start', hub)
            if caddy in written:
                run('systemctl', 'reload', 'caddy')
        except Exception as rollback:
            raise RuntimeError('Restore the previous installation from ' + str(backup)) from rollback
        raise RuntimeError('Service update failed. Previous files restored from ' + str(backup)) from failure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    source = args.source_dir.resolve()
    if os.geteuid() != 0:
        parser.error('Run as root on the existing VPS panel.')
    required = ['scripts/' + name for name in set(HUB_MODULES + WORKER_MODULES)]
    required += ['assets/routes.js', 'assets/routes.css', 'deploy/route-hub.caddy',
                 'deploy/yunshao-route-hub.service', 'deploy/upgrade-route-worker.sh', 'deploy/install.sh']
    if any(not (source / name).is_file() for name in required):
        parser.error('The reviewed source tree is incomplete.')
    # Published versioned assets are immutable. Check every candidate before
    # touching service state, aliases or the web UI.
    public = Path('/srv/yunshao-web/yunshao-routes/worker-v160')
    public_sources = {name: source / 'scripts' / name for name in WORKER_MODULES}
    public_sources.update({'upgrade.sh': source / 'deploy/upgrade-route-worker.sh',
                           'install.sh': source / 'deploy/install.sh'})
    for relative, origin in public_sources.items():
        target = public / relative
        if target.exists() and target.read_bytes() != origin.read_bytes():
            raise ValueError('Versioned worker-v160 assets already exist with different bytes; publish a new version.')
    credentials = Path('/etc/yunshao-route-hub/credentials.json')
    caddy = Path('/etc/caddy/Caddyfile')
    if not credentials.is_file() or not caddy.is_file():
        parser.error('An existing YunShao panel is required.')
    original_caddy = caddy.read_text(encoding='utf8')
    updated = upgrade_caddy(original_caddy)
    # Validate beside the real Caddyfile to preserve relative import paths.
    # A rejected configuration must leave the running service untouched.
    if updated != original_caddy:
        with tempfile.NamedTemporaryFile(dir=caddy.parent, mode='w', encoding='utf8') as candidate:
            candidate.write(updated)
            candidate.flush()
            run('caddy', 'validate', '--config', candidate.name, '--adapter', 'caddyfile')
    for filename in set(HUB_MODULES + WORKER_MODULES):
        compile((source/'scripts'/filename).read_text(encoding='utf8'), filename, 'exec')
    run('sh', '-n', str(source/'deploy/upgrade-route-worker.sh'))
    run('bash', '-n', str(source/'deploy/install.sh'))
    backup = Path('/var/backups/yunshao-routes') / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-web-v170')
    backup.mkdir(parents=True, mode=0o700)
    snapshots = [caddy, Path('/opt/yunshao-route-hub'), Path('/srv/yunshao-web/yunshao-routes'),
                 Path('/etc/systemd/system/yunshao-route-hub.service')]
    for path in snapshots:
        if path.exists():
            dest = backup / str(path).lstrip('/')
            dest.parent.mkdir(parents=True, exist_ok=True)
            if path.is_dir(): shutil.copytree(path, dest)
            else: shutil.copy2(path, dest)
    # Use the reviewed helpers above, including their RPC compatibility fixes,
    # before replacing the installed hub or updating panel settings.
    sys.path.insert(0, str(source/'scripts'))
    import route_hub as source_hub
    rpc = source_hub.KomariRPC('http://127.0.0.1:25774', credentials)
    write(backup/'nodes-before.json', json.dumps(rpc.nodes(), ensure_ascii=False))
    with sqlite3.connect('file:/var/lib/yunshao-monitor/data/komari.db?mode=ro', uri=True) as db:
        row = db.execute("SELECT value FROM configs WHERE key='custom_body'").fetchone()
    custom = json.loads(row[0]) if row else ''
    if not isinstance(custom, str): raise ValueError('Invalid existing custom_body')
    write(backup/'custom-body-before.json', json.dumps(custom, ensure_ascii=False))
    Path('/var/lib/yunshao-route-hub').mkdir(parents=True, exist_ok=True, mode=0o700)
    if caddy.read_text(encoding='utf8') != original_caddy:
        raise ValueError('The Caddy configuration changed during installation.')
    files = {Path('/opt/yunshao-route-hub')/name: ((source/'scripts'/name).read_bytes(), 0o700)
             for name in HUB_MODULES}
    web = public.parent
    public.mkdir(parents=True, exist_ok=True, mode=0o755)
    public.chmod(0o755)
    for name in ['routes.js', 'routes.css']:
        files[web/name] = ((source/'assets'/name).read_bytes(), 0o644)
    files[web/'upgrade-route-worker.sh'] = (public_sources['upgrade.sh'].read_bytes(), 0o644)
    for name, path in public_sources.items():
        files[public/name] = (path.read_bytes(), 0o644)
    if updated != original_caddy:
        files[caddy] = (updated.encode('utf8'), stat.S_IMODE(caddy.stat().st_mode))
    files[Path('/etc/systemd/system/yunshao-route-hub.service')] = (
        (source/'deploy/yunshao-route-hub.service').read_bytes(), 0o644)
    install_files(files, caddy, backup)
    fragment = ('<!-- yunshao-route-ui-v170 -->\n'
                '<link rel="stylesheet" href="/yunshao-routes/routes.css?v=1.7.0">\n'
                '<script defer src="/yunshao-routes/routes.js?v=1.7.0"></script>\n'
                '<!-- /yunshao-route-ui-v170 -->')
    custom = re.sub(r'<!-- yunshao-route-ui-v\d+ -->.*?<!-- /yunshao-route-ui-v\d+ -->',
                    '', custom, flags=re.S).rstrip() + '\n' + fragment
    rpc.call('admin:editSettings', {'custom_body': custom})
    # The panel can also be monitored as a node. Updating its worker uses the
    # same fixed upgrade script and does not restart the metric agent.
    if Path('/opt/yunshao-agent/config.json').is_file():
        run('bash', str(source/'deploy/upgrade-route-worker.sh'), '--source-dir', str(source))
    print('Route web manager installed. Private rollback backup:', backup)
    print('Schedule: NodeQuality 08:00, TcpQuality 09:00 and 21:00 Asia/Shanghai; manual jobs use the same queue.')
    print('Other VPS nodes need the one-time route-worker upgrade if not already connected.')


if __name__ == '__main__':
    main()
