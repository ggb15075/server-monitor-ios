#!/usr/bin/env python3
"""Upgrade an existing YunShao Komari VPS panel with the route job manager.

Run as root from a reviewed source tree. This script keeps a private backup,
reuses existing local credentials, and never changes metric-agent settings.
"""
from datetime import datetime, timezone
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True)


def write(path, value, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.route-update.tmp')
    temporary.write_bytes(value if isinstance(value, bytes) else value.encode('utf8'))
    temporary.chmod(mode)
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    source = args.source_dir.resolve()
    if os.geteuid() != 0:
        parser.error('Run as root on the existing VPS panel.')
    required = ['scripts/route_hub.py', 'scripts/route_jobs.py', 'scripts/ip_quality.py', 'scripts/native_quality.py', 'scripts/collect_ip_quality.py', 'scripts/detect_routes.py',
                'scripts/route_worker.py', 'scripts/nodequality_report.py', 'scripts/enroll_agent.py', 'scripts/netquality_route.py',
                'scripts/vendor/netquality/nexttrace_route.sh', 'scripts/vendor/netquality/LICENSE',
                'scripts/vendor/netquality/UPSTREAM.json', 'assets/routes.js',
                'assets/routes.css', 'deploy/route-hub.caddy', 'deploy/yunshao-route-hub.service',
                'deploy/upgrade-route-worker.sh']
    if any(not (source / name).is_file() for name in required):
        parser.error('The reviewed source tree is incomplete.')
    # Published versioned assets are immutable. Check every candidate before
    # touching service state, aliases or the web UI.
    public = Path('/srv/yunshao-web/yunshao-routes/worker-v154')
    public_sources = {name: source / 'scripts' / name for name in (
        'detect_routes.py', 'route_worker.py', 'enroll_agent.py', 'collect_ip_quality.py', 'nodequality_report.py',
        'netquality_route.py', 'vendor/netquality/nexttrace_route.sh',
        'vendor/netquality/LICENSE', 'vendor/netquality/UPSTREAM.json')}
    public_sources.update({'upgrade.sh': source / 'deploy/upgrade-route-worker.sh',
                           'install.sh': source / 'deploy/install.sh'})
    for relative, origin in public_sources.items():
        target = public / relative
        if target.exists() and target.read_bytes() != origin.read_bytes():
            raise ValueError('Versioned worker-v154 assets already exist with different bytes; publish a new version.')
    credentials = Path('/etc/yunshao-route-hub/credentials.json')
    caddy = Path('/etc/caddy/Caddyfile')
    if not credentials.is_file() or not caddy.is_file() or not Path('/opt/yunshao-route/nexttrace').is_file():
        parser.error('The existing YunShao panel and NextTrace are required.')
    for filename in ['route_hub.py', 'route_jobs.py', 'ip_quality.py', 'native_quality.py', 'collect_ip_quality.py', 'nodequality_report.py', 'detect_routes.py', 'route_worker.py', 'netquality_route.py']:
        compile((source/'scripts'/filename).read_text(encoding='utf8'), filename, 'exec')
    run('bash', '-n', str(source/'deploy/upgrade-route-worker.sh'))
    backup = Path('/var/backups/yunshao-routes') / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-web-v154')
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
    run('systemctl', 'stop', 'yunshao-route-hub.service')
    for name in ['route_hub.py', 'route_jobs.py', 'ip_quality.py', 'native_quality.py', 'detect_routes.py', 'netquality_route.py',
                 'vendor/netquality/nexttrace_route.sh', 'vendor/netquality/LICENSE', 'vendor/netquality/UPSTREAM.json']:
        write(Path('/opt/yunshao-route-hub')/name, (source/'scripts'/name).read_bytes(), 0o700)
    web = Path('/srv/yunshao-web/yunshao-routes')
    web.mkdir(parents=True, exist_ok=True, mode=0o755)
    for name in ['routes.js', 'routes.css']:
        write(web/name, (source/'assets'/name).read_bytes(), 0o644)
    # Public assets contain code and pinned checksums only, never registration
    # keys or the hub's administrator identity.
    worker_script = (source/'deploy/upgrade-route-worker.sh').read_text(encoding='utf8')
    worker_script = worker_script.replace('__YUNSHAO_ASSET_BASE__', '/yunshao-routes/worker-v154')
    write(web/'upgrade-route-worker.sh', worker_script, 0o644)
    bundle = web/'worker-v154'
    bundle.mkdir(exist_ok=True, mode=0o755)
    for name in ['detect_routes.py', 'route_worker.py', 'enroll_agent.py', 'collect_ip_quality.py', 'nodequality_report.py', 'netquality_route.py',
                 'vendor/netquality/nexttrace_route.sh', 'vendor/netquality/LICENSE', 'vendor/netquality/UPSTREAM.json']:
        write(bundle/name, (source/'scripts'/name).read_bytes(), 0o644)
        for directory in (bundle/name).parents:
            if directory == web: break
            directory.chmod(0o755)
    write(bundle/'upgrade.sh', worker_script, 0o644)
    write(bundle/'install.sh', (source/'deploy/install.sh').read_bytes(), 0o644)
    old = caddy.read_text(encoding='utf8')
    if 'handle /api/yunshao/routes {' in old:
        updated = old.replace('handle /api/yunshao/routes {',
            '@yunshao_routes path /api/yunshao/routes /api/yunshao/routes/*\n    handle @yunshao_routes {', 1)
    elif 'handle @yunshao_routes {' in old:
        updated = old
    else:
        raise ValueError('Unrecognized existing Caddy route-hub configuration')
    write(caddy, updated, 0o644)
    try:
        run('caddy', 'validate', '--config', str(caddy), '--adapter', 'caddyfile')
    except Exception:
        shutil.copy2(backup/'etc/caddy/Caddyfile', caddy)
        raise
    write(Path('/etc/systemd/system/yunshao-route-hub.service'),
          (source/'deploy/yunshao-route-hub.service').read_bytes(), 0o644)
    run('systemctl', 'daemon-reload')
    run('systemctl', 'restart', 'yunshao-route-hub.service')
    run('systemctl', 'reload', 'caddy')
    fragment = ('<!-- yunshao-route-ui-v154 -->\n'
                '<link rel="stylesheet" href="/yunshao-routes/routes.css?v=1.5.4">\n'
                '<script defer src="/yunshao-routes/routes.js?v=1.5.4"></script>\n'
                '<!-- /yunshao-route-ui-v154 -->')
    custom = re.sub(r'<!-- yunshao-route-ui-v\d+ -->.*?<!-- /yunshao-route-ui-v\d+ -->',
                    '', custom, flags=re.S).rstrip() + '\n' + fragment
    rpc.call('admin:editSettings', {'custom_body': custom})
    # The panel can also be monitored as a node. Updating its worker uses the
    # same fixed upgrade script and does not restart the metric agent.
    run('bash', str(source/'deploy/upgrade-route-worker.sh'), '--source-dir', str(source))
    print('Route web manager installed. Private rollback backup:', backup)
    print('Schedule: daily 08:00 Asia/Shanghai; manual jobs use the same queue.')
    print('Other VPS nodes need the one-time route-worker upgrade if not already connected.')


if __name__ == '__main__':
    main()
