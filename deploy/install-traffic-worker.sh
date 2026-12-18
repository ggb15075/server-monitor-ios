#!/bin/sh
# From a pinned source bundle: sh deploy/install-traffic-worker.sh auto
# "auto" accepts only one device-backed default-route interface. Review the selected
# interface against the provider's billed NIC. Pass a name explicitly if needed.
# Undo the worker only: sh deploy/install-traffic-worker.sh --remove
set -eu
umask 077
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH

fail() { printf '%s\n' "$*" >&2; exit 1; }
if [ "$#" -ne 1 ] || [ "$1" = "--help" ]; then
    echo "Usage: sh deploy/install-traffic-worker.sh auto | INTERFACE | --remove"
    exit 2
fi
[ "$(id -u)" = 0 ] && [ -d /run/systemd/system ] || fail "Requires Debian with systemd, running as root."
dir=/opt/yunshao-traffic
service=/etc/systemd/system/yunshao-traffic.service
timer=/etc/systemd/system/yunshao-traffic.timer
worker=$dir/traffic_worker.py
manifest=$dir/manifest.sha256
marker='# Managed by YunShao traffic worker v1'
for path in "$dir" "$service" "$timer" "$worker"; do
    [ ! -L "$path" ] || fail "Refusing to replace a symbolic link."
done

verify_manifest() {
    [ -f "$manifest" ] && [ ! -L "$manifest" ] || return 1
    # A truncated checksum list can still pass --check for the remaining files.
    # Require the complete list in its original order before following any paths.
    [ "$(cut -c 67- "$manifest")" = "$(printf '%s\n' "$worker" "$service" "$timer")" ] || return 1
    (cd / && sha256sum --check --status --strict "$manifest")
}

if [ "$1" = --remove ]; then
    grep -Fqx "$marker" "$service" && grep -Fqx "$marker" "$timer" ||
        fail "No managed traffic units found."
    verify_manifest || fail "Managed files changed since installation. Review them before removal."
    systemctl disable --now yunshao-traffic.timer
    systemctl stop yunshao-traffic.service
    rm -f -- "$service" "$timer" "$worker" "$manifest"
    rmdir "$dir" 2>/dev/null || true
    systemctl daemon-reload
    echo "Traffic worker removed. The vnStat database and agent settings are unchanged."
    exit 0
fi

if [ "$1" = auto ]; then
    command -v ip >/dev/null 2>&1 || fail "The iproute2 ip command is required to detect the default route."
    routes4=$(ip -o route show default) || fail "Cannot inspect IPv4 default routes. Select the billed interface explicitly."
    routes6=$(ip -o -6 route show default) || fail "Cannot inspect IPv6 default routes. Select the billed interface explicitly."
    route_devices=$(
        printf '%s\n' "$routes4" "$routes6" |
            awk '{ for (i = 1; i < NF; i++) if ($i == "dev") print $(i + 1) }' | sort -u
    )
    [ -n "$route_devices" ] || fail "No default-route interface found. Select the billed interface explicitly."
    [ "$(printf '%s\n' "$route_devices" | wc -l | tr -d ' ')" = 1 ] ||
        fail "Multiple default-route interfaces found. Review the billed interface and pass its name explicitly."
    iface=$route_devices
    [ -d "/sys/class/net/$iface/device" ] ||
        fail "The default-route interface has no device mapping. Review and pass the billed interface explicitly."
    printf 'Selected unique device-backed default-route interface: %s\n' "$iface" >&2
else
    iface=$1
fi
case "$iface" in
    ''|*[!A-Za-z0-9_.-]*) fail "Invalid interface name." ;;
esac
[ "${#iface}" -le 15 ] || fail "Invalid interface name."

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
source=$source_dir/scripts/traffic_worker.py
config=/opt/yunshao-agent/config.json
[ -f "$source" ] && [ ! -L "$source" ] || fail "Keep scripts/traffic_worker.py alongside deploy in the source bundle."
[ -f "$config" ] && [ ! -L "$config" ] || fail "YunShao Agent is missing."
version=$(systemctl --version | awk 'NR == 1 {print $2}')
[ "$version" -ge 247 ] || fail "systemd 247 or newer is needed for LoadCredential."
/usr/bin/python3 -I -B "$source" --interface "$iface" --check-config
[ -d "/sys/class/net/$iface" ] || fail "No interface with this name."

# Never overwrite a previously installed or customized job.
if [ -e "$dir" ] || [ -e "$service" ] || [ -e "$timer" ]; then
    if verify_manifest && [ -f "$worker" ] && cmp -s "$source" "$worker" &&
       grep -Fqx "$marker" "$service" && grep -Fqx "$marker" "$timer" &&
       grep -Fq -- "--interface $iface " "$service"; then
        systemctl start yunshao-traffic.service
        systemctl enable --now yunshao-traffic.timer
        exit 0
    fi
    fail "Traffic installation already exists. Review it before changing the selected interface."
fi
for unit in yunshao-traffic.service yunshao-traffic.timer; do
    [ "$(systemctl show --property=LoadState --value "$unit")" = not-found ] ||
        fail "A unit with this name already exists."
done

if [ ! -x /usr/bin/vnstat ]; then
    install_vnstat() {
        DEBIAN_FRONTEND=noninteractive apt-get -y --no-remove --no-upgrade --no-install-recommends install vnstat
    }
    if ! install_vnstat; then
        apt-get update
        install_vnstat
    fi
    systemctl enable --now vnstat.service
fi
systemctl is-active --quiet vnstat.service || fail "Existing vnStat is inactive. Check the daemon before installing."
getent group vnstat >/dev/null || fail "The vnstat system group is missing."
# A new database may take a save interval to appear. Never clear or recreate an interface.
attempt=0
until problem=$(/usr/bin/python3 -I -B "$source" --interface "$iface" --check 2>&1 >/dev/null); do
    if [ "$attempt" = 0 ] || [ "$attempt" = 36 ]; then
        printf '%s\n' "$problem" >&2
    fi
    [ "$attempt" -lt 36 ] || fail "No usable vnStat sample after six minutes. Check vnstat --dbiflist and vnstat.service."
    if [ "$attempt" = 0 ]; then echo "Waiting for vnStat to save a current sample."; fi
    attempt=$((attempt + 1))
    sleep 10
done

mkdir -m 0755 "$dir"
rollback() {
    systemctl disable --now yunshao-traffic.timer >/dev/null 2>&1 || true
    systemctl stop yunshao-traffic.service >/dev/null 2>&1 || true
    rm -f -- "$worker" "$service" "$timer" "$manifest"
    rmdir "$dir" 2>/dev/null || true
    systemctl daemon-reload || true
}
trap rollback EXIT
trap 'exit 1' HUP INT TERM
install -m 0644 "$source" "$worker"
cat >"$service" <<EOF
$marker
[Unit]
Description=YunShao vnStat counter publisher
After=network-online.target vnstat.service
Wants=network-online.target

[Service]
Type=oneshot
DynamicUser=yes
SupplementaryGroups=vnstat
LoadCredential=agent.json:$config
ExecStart=/usr/bin/python3 -I -B $worker --interface $iface --agent-config %d/agent.json
TimeoutStartSec=45
NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
UMask=0077
EOF
cat >"$timer" <<EOF
$marker
[Unit]
Description=Send the selected interface counters every five minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
RandomizedDelaySec=10s
AccuracySec=15s

[Install]
WantedBy=timers.target
EOF
chmod 0644 "$timer" "$service"
sha256sum "$worker" "$service" "$timer" >"$manifest"
chmod 0600 "$manifest"
systemctl daemon-reload
# Exercise the sandbox and require a real hub acknowledgement before enabling the timer.
systemctl start yunshao-traffic.service
systemctl enable --now yunshao-traffic.timer
systemctl is-active --quiet yunshao-traffic.timer
trap - EXIT HUP INT TERM
printf 'YunShao traffic reporting is active on %s.\n' "$iface"
