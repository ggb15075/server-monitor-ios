#!/usr/bin/env bash
# YunShao VPS bootstrap. Shared registration keys never go in the public source.
set -euo pipefail
umask 077

TASK_SOURCE_URL=''
TASK_ENROLL_SHA256='fa0eb5e594e8534820d2d27aba48e4695926f6bf74823eac4c38b6ac51af62cc'
TASK_ROUTES_SHA256='daf8049074f7b9d5e97c2026168e0c1bfad18f89a23efc12593dea9458dd9d9d'
TASK_WORKER_SHA256='2af0bf2b215cfe42a575685ae16f5743686f8c022f24aca4e681f6e2f1bba6ed'
TASK_NATIVE_SHA256='7507103892d494321ff5148312395050a3ab3eb3441acee453e3cf347c60043b'
TASK_NODEQUALITY_SHA256='edc9f74576a365499133863c022d41b3ae9f277846a0866951c7788758871f86'
TASK_ADAPTER_SHA256='2d1bd18d348dc5ac3233973cb700a9bc2380fdd84cc06e509948295b0715f4ef'
TASK_VENDOR_SHA256='5a328631d2b979f4168421140e09630bf92a89f3412021eeee9d5cd1519a3c65'
TASK_LICENSE_SHA256='8486a10c4393cee1c25392769ddd3b2d6c242d6ec7928e1414efff7dfb2f07ef'
TASK_UPSTREAM_SHA256='4862110feea6515a4e3516573143e9c0b1cb5d0759adcf9b41600edd517a41a8'
TASK_ENDPOINT=''
TASK_NAME=''
TASK_KEY=''
TASK_TOKEN=''
TASK_ALLOW_HTTP=0
TASK_CHECK=0

task_usage() {
  cat <<'USAGE'
YunShao VPS installer: Linux amd64/arm64 with systemd, run as root.
  bash install.sh --endpoint https://monitor.example.com --auto-discovery 'REGISTRATION_KEY' [--name 'server-name']
  bash install.sh --endpoint https://monitor.example.com --token 'THIS_NODES_TOKEN'
  bash install.sh --endpoint https://monitor.example.com --check

--auto-discovery is the dedicated registration key, not the panel administrator API Key.
--name defaults to the hostname. Komari prefixes auto-discovered names with Auto-.
Repeated installation reuses this host's saved node token; it does not add another node.
--allow-http explicitly permits plain HTTP for a trusted LAN or local test endpoint.
USAGE
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --endpoint|-e) [ "$#" -ge 2 ] || { task_usage; exit 2; }; TASK_ENDPOINT=$2; shift 2 ;;
    --name) [ "$#" -ge 2 ] || { task_usage; exit 2; }; TASK_NAME=$2; shift 2 ;;
    --auto-discovery) [ "$#" -ge 2 ] || { task_usage; exit 2; }; TASK_KEY=$2; shift 2 ;;
    --token|-t) [ "$#" -ge 2 ] || { task_usage; exit 2; }; TASK_TOKEN=$2; shift 2 ;;
    --allow-http) TASK_ALLOW_HTTP=1; shift ;;
    --check) TASK_CHECK=1; shift ;;
    --help|-h) task_usage; exit 0 ;;
    *) echo 'Unknown option. Use --help.' >&2; exit 2 ;;
  esac
done

[ -n "$TASK_ENDPOINT" ] || { task_usage; exit 2; }
[ -z "$TASK_KEY" ] || [ -z "$TASK_TOKEN" ] || { echo 'Choose --auto-discovery or --token.' >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo 'Run this installer as root.' >&2; exit 1; }
[ "$(uname -s)" = Linux ] || { echo 'This installer supports Linux only.' >&2; exit 1; }
case "$(uname -m)" in x86_64|amd64|aarch64|arm64) ;; *) echo 'Use Linux amd64 or arm64.' >&2; exit 1;; esac
command -v systemctl >/dev/null || { echo 'This installer needs systemd.' >&2; exit 1; }

if [ "$TASK_CHECK" = 1 ]; then
  command -v python3 >/dev/null && command -v curl >/dev/null || { echo 'Check needs existing python3 and curl; nothing was installed.' >&2; exit 1; }
else
if ! command -v python3 >/dev/null || ! command -v curl >/dev/null || { [ ! -r /etc/ssl/certs/ca-certificates.crt ] && [ ! -r /etc/pki/tls/certs/ca-bundle.crt ]; }; then
  if command -v apt-get >/dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y --no-install-recommends python3 curl ca-certificates
  elif command -v dnf >/dev/null; then
    dnf install -y python3 curl ca-certificates
  elif command -v yum >/dev/null; then
    yum install -y python3 curl ca-certificates
  else
    echo 'Install python3, curl and ca-certificates with your package manager, then retry.' >&2
    exit 1
  fi
fi
fi

# A checked-out source tree uses its own reviewed helpers (also used by CI).
# Standalone downloads use the current panel version and fixed helper hashes.
TASK_LOCAL_SOURCE=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd) || TASK_LOCAL_SOURCE=''
TASK_STAGE=''
if [ -n "$TASK_LOCAL_SOURCE" ] && [ -f "$TASK_LOCAL_SOURCE/scripts/enroll_agent.py" ] && [ -f "$TASK_LOCAL_SOURCE/scripts/detect_routes.py" ] && [ -f "$TASK_LOCAL_SOURCE/scripts/route_worker.py" ] && [ -f "$TASK_LOCAL_SOURCE/scripts/collect_ip_quality.py" ] && [ -f "$TASK_LOCAL_SOURCE/scripts/nodequality_report.py" ] && [ -f "$TASK_LOCAL_SOURCE/scripts/netquality_route.py" ] && [ -f "$TASK_LOCAL_SOURCE/scripts/vendor/netquality/nexttrace_route.sh" ] && [ -f "$TASK_LOCAL_SOURCE/scripts/vendor/netquality/LICENSE" ] && [ -f "$TASK_LOCAL_SOURCE/scripts/vendor/netquality/UPSTREAM.json" ]; then
  TASK_SCRIPTS="$TASK_LOCAL_SOURCE/scripts"
else
  TASK_STAGE=$(mktemp -d /tmp/yunshao-bootstrap.XXXXXX)
  trap 'if [ -n "$TASK_STAGE" ]; then rm -rf -- "$TASK_STAGE"; fi' EXIT HUP INT TERM
  TASK_SCRIPTS=$TASK_STAGE
  TASK_SOURCE_URL=$(python3 - "$TASK_ENDPOINT" <<'PY'
import sys
from urllib.parse import urlsplit
parts=urlsplit(sys.argv[1])
if parts.scheme!='https' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or parts.path not in ('','/'):
    raise SystemExit('Standalone installation needs a plain HTTPS panel endpoint with worker-v154 assets; use a local source for LAN HTTP.')
print(parts.scheme+'://'+parts.netloc+'/yunshao-routes/worker-v154')
PY
)
  mkdir -m 700 -p "$TASK_SCRIPTS/vendor/netquality"
  command -v sha256sum >/dev/null
  for TASK_HELPER in enroll_agent.py detect_routes.py route_worker.py collect_ip_quality.py nodequality_report.py netquality_route.py vendor/netquality/nexttrace_route.sh vendor/netquality/LICENSE vendor/netquality/UPSTREAM.json; do
    curl --fail --location --silent --show-error --connect-timeout 15 --max-time 60 \
      --proto '=https' --proto-redir '=https' "$TASK_SOURCE_URL/$TASK_HELPER" -o "$TASK_SCRIPTS/$TASK_HELPER"
  done
  printf '%s  %s\n' "$TASK_ENROLL_SHA256" "$TASK_SCRIPTS/enroll_agent.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_ROUTES_SHA256" "$TASK_SCRIPTS/detect_routes.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_WORKER_SHA256" "$TASK_SCRIPTS/route_worker.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_NATIVE_SHA256" "$TASK_SCRIPTS/collect_ip_quality.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_NODEQUALITY_SHA256" "$TASK_SCRIPTS/nodequality_report.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_ADAPTER_SHA256" "$TASK_SCRIPTS/netquality_route.py" | sha256sum --check
  printf '%s  %s\n' "$TASK_VENDOR_SHA256" "$TASK_SCRIPTS/vendor/netquality/nexttrace_route.sh" | sha256sum --check
  printf '%s  %s\n' "$TASK_LICENSE_SHA256" "$TASK_SCRIPTS/vendor/netquality/LICENSE" | sha256sum --check
  printf '%s  %s\n' "$TASK_UPSTREAM_SHA256" "$TASK_SCRIPTS/vendor/netquality/UPSTREAM.json" | sha256sum --check
fi

export YUNSHAO_INSTALL_AD_KEY="$TASK_KEY"
export YUNSHAO_INSTALL_NODE_TOKEN="$TASK_TOKEN"
TASK_KEY=''
TASK_TOKEN=''
TASK_OPTIONS=(--endpoint "$TASK_ENDPOINT" --source-dir "$TASK_SCRIPTS")
[ -z "$TASK_NAME" ] || TASK_OPTIONS+=(--name "$TASK_NAME")
[ "$TASK_ALLOW_HTTP" = 0 ] || TASK_OPTIONS+=(--allow-http)
[ "$TASK_CHECK" = 0 ] || TASK_OPTIONS+=(--check)
python3 "$TASK_SCRIPTS/enroll_agent.py" "${TASK_OPTIONS[@]}"
unset YUNSHAO_INSTALL_AD_KEY YUNSHAO_INSTALL_NODE_TOKEN
