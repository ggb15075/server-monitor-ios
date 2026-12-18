# 七台已有 VPS 的流量采集器

请先确认主控接收端已升级到 1.7.0，再在每台 VPS 的 root 终端执行一次。上海主控自身无需安装。适用于已安装云哨 Agent 的 Debian 12 或 13，需有 curl、iproute2、Python 3、systemd 和 HTTPS 面板配置。每条命令相同，由各机本地配置识别节点，不要把任何密钥贴到终端命令或聊天中。

命令锁定[采集器提交 bf442729cd](https://github.com/ggb15075/server-monitor-ios/commit/bf442729cd9aa333cea39404bf3abc98c6289e9e)。两个文件均通过 SHA-256 校验后才运行。脚本自动选择唯一有设备映射的默认路由网卡。请核对打印的网卡名与商家计费口一致。若有歧义会停止，确认后可将末尾的 `auto` 改为真实接口名。缺少 vnStat 时会通过 apt 安装，首次采样可能需要约六分钟。

## VPS 1

```sh
(set -eu; umask 077; [ "$(id -u)" = 0 ] || { echo "Run as root"; exit 1; }; d=$(mktemp -d); trap 'rm -rf -- "$d"' EXIT; cd "$d"; mkdir deploy scripts; url=https://raw.githubusercontent.com/ggb15075/server-monitor-ios/bf442729cd9aa333cea39404bf3abc98c6289e9e; for f in deploy/install-traffic-worker.sh scripts/traffic_worker.py; do curl -qfsSL --proto '=https' --proto-redir '=https' --retry 2 --connect-timeout 15 --max-time 90 "$url/$f" -o "$f"; done; printf '%s\n' 'faa6133088ef4485fa74a80a7a560448428d1982ba5f3abfea0ab753797fc7b5  deploy/install-traffic-worker.sh' '26c13c6101f30c07cd520795aa4d188ff09fccbddcdd57a96251d924fdc1db3c  scripts/traffic_worker.py' | sha256sum -c --strict -; sh deploy/install-traffic-worker.sh auto)
```

## VPS 2

```sh
(set -eu; umask 077; [ "$(id -u)" = 0 ] || { echo "Run as root"; exit 1; }; d=$(mktemp -d); trap 'rm -rf -- "$d"' EXIT; cd "$d"; mkdir deploy scripts; url=https://raw.githubusercontent.com/ggb15075/server-monitor-ios/bf442729cd9aa333cea39404bf3abc98c6289e9e; for f in deploy/install-traffic-worker.sh scripts/traffic_worker.py; do curl -qfsSL --proto '=https' --proto-redir '=https' --retry 2 --connect-timeout 15 --max-time 90 "$url/$f" -o "$f"; done; printf '%s\n' 'faa6133088ef4485fa74a80a7a560448428d1982ba5f3abfea0ab753797fc7b5  deploy/install-traffic-worker.sh' '26c13c6101f30c07cd520795aa4d188ff09fccbddcdd57a96251d924fdc1db3c  scripts/traffic_worker.py' | sha256sum -c --strict -; sh deploy/install-traffic-worker.sh auto)
```

## VPS 3

```sh
(set -eu; umask 077; [ "$(id -u)" = 0 ] || { echo "Run as root"; exit 1; }; d=$(mktemp -d); trap 'rm -rf -- "$d"' EXIT; cd "$d"; mkdir deploy scripts; url=https://raw.githubusercontent.com/ggb15075/server-monitor-ios/bf442729cd9aa333cea39404bf3abc98c6289e9e; for f in deploy/install-traffic-worker.sh scripts/traffic_worker.py; do curl -qfsSL --proto '=https' --proto-redir '=https' --retry 2 --connect-timeout 15 --max-time 90 "$url/$f" -o "$f"; done; printf '%s\n' 'faa6133088ef4485fa74a80a7a560448428d1982ba5f3abfea0ab753797fc7b5  deploy/install-traffic-worker.sh' '26c13c6101f30c07cd520795aa4d188ff09fccbddcdd57a96251d924fdc1db3c  scripts/traffic_worker.py' | sha256sum -c --strict -; sh deploy/install-traffic-worker.sh auto)
```

## VPS 4

```sh
(set -eu; umask 077; [ "$(id -u)" = 0 ] || { echo "Run as root"; exit 1; }; d=$(mktemp -d); trap 'rm -rf -- "$d"' EXIT; cd "$d"; mkdir deploy scripts; url=https://raw.githubusercontent.com/ggb15075/server-monitor-ios/bf442729cd9aa333cea39404bf3abc98c6289e9e; for f in deploy/install-traffic-worker.sh scripts/traffic_worker.py; do curl -qfsSL --proto '=https' --proto-redir '=https' --retry 2 --connect-timeout 15 --max-time 90 "$url/$f" -o "$f"; done; printf '%s\n' 'faa6133088ef4485fa74a80a7a560448428d1982ba5f3abfea0ab753797fc7b5  deploy/install-traffic-worker.sh' '26c13c6101f30c07cd520795aa4d188ff09fccbddcdd57a96251d924fdc1db3c  scripts/traffic_worker.py' | sha256sum -c --strict -; sh deploy/install-traffic-worker.sh auto)
```

## VPS 5

```sh
(set -eu; umask 077; [ "$(id -u)" = 0 ] || { echo "Run as root"; exit 1; }; d=$(mktemp -d); trap 'rm -rf -- "$d"' EXIT; cd "$d"; mkdir deploy scripts; url=https://raw.githubusercontent.com/ggb15075/server-monitor-ios/bf442729cd9aa333cea39404bf3abc98c6289e9e; for f in deploy/install-traffic-worker.sh scripts/traffic_worker.py; do curl -qfsSL --proto '=https' --proto-redir '=https' --retry 2 --connect-timeout 15 --max-time 90 "$url/$f" -o "$f"; done; printf '%s\n' 'faa6133088ef4485fa74a80a7a560448428d1982ba5f3abfea0ab753797fc7b5  deploy/install-traffic-worker.sh' '26c13c6101f30c07cd520795aa4d188ff09fccbddcdd57a96251d924fdc1db3c  scripts/traffic_worker.py' | sha256sum -c --strict -; sh deploy/install-traffic-worker.sh auto)
```

## VPS 6

```sh
(set -eu; umask 077; [ "$(id -u)" = 0 ] || { echo "Run as root"; exit 1; }; d=$(mktemp -d); trap 'rm -rf -- "$d"' EXIT; cd "$d"; mkdir deploy scripts; url=https://raw.githubusercontent.com/ggb15075/server-monitor-ios/bf442729cd9aa333cea39404bf3abc98c6289e9e; for f in deploy/install-traffic-worker.sh scripts/traffic_worker.py; do curl -qfsSL --proto '=https' --proto-redir '=https' --retry 2 --connect-timeout 15 --max-time 90 "$url/$f" -o "$f"; done; printf '%s\n' 'faa6133088ef4485fa74a80a7a560448428d1982ba5f3abfea0ab753797fc7b5  deploy/install-traffic-worker.sh' '26c13c6101f30c07cd520795aa4d188ff09fccbddcdd57a96251d924fdc1db3c  scripts/traffic_worker.py' | sha256sum -c --strict -; sh deploy/install-traffic-worker.sh auto)
```

## VPS 7

```sh
(set -eu; umask 077; [ "$(id -u)" = 0 ] || { echo "Run as root"; exit 1; }; d=$(mktemp -d); trap 'rm -rf -- "$d"' EXIT; cd "$d"; mkdir deploy scripts; url=https://raw.githubusercontent.com/ggb15075/server-monitor-ios/bf442729cd9aa333cea39404bf3abc98c6289e9e; for f in deploy/install-traffic-worker.sh scripts/traffic_worker.py; do curl -qfsSL --proto '=https' --proto-redir '=https' --retry 2 --connect-timeout 15 --max-time 90 "$url/$f" -o "$f"; done; printf '%s\n' 'faa6133088ef4485fa74a80a7a560448428d1982ba5f3abfea0ab753797fc7b5  deploy/install-traffic-worker.sh' '26c13c6101f30c07cd520795aa4d188ff09fccbddcdd57a96251d924fdc1db3c  scripts/traffic_worker.py' | sha256sum -c --strict -; sh deploy/install-traffic-worker.sh auto)
```

## 验收和移除

计时器每五分钟发送一次。若显示 `Traffic installation already exists`，先检查服务、网卡及文件改动，不要删除数据库重试。用下面的命令检查计时器、上一次运行结果和 vnStat 管理的接口。

```sh
systemctl is-active yunshao-traffic.timer && systemctl show yunshao-traffic.service -p Result -p ExecMainStatus && vnstat --dbiflist
```

正常应看到 `active`、`Result=success` 和 `ExecMainStatus=0`。用面板管理员身份进入云哨，刷新并打开该节点的「校准账期流量」。使用商家后台当前读数、正确单位、方向、结算时区和下次重置时间。详见[统计说明](TRAFFIC.md)。

需要卸载时在对应主机执行下面一行，仅移除本采集器，保留 vnStat 数据库、系统软件包和 Agent。文件被手工改过时会拒绝卸载。

```sh
(set -eu; umask 077; [ "$(id -u)" = 0 ] || { echo "Run as root"; exit 1; }; d=$(mktemp -d); trap 'rm -rf -- "$d"' EXIT; cd "$d"; mkdir deploy scripts; url=https://raw.githubusercontent.com/ggb15075/server-monitor-ios/bf442729cd9aa333cea39404bf3abc98c6289e9e; for f in deploy/install-traffic-worker.sh scripts/traffic_worker.py; do curl -qfsSL --proto '=https' --proto-redir '=https' --retry 2 --connect-timeout 15 --max-time 90 "$url/$f" -o "$f"; done; printf '%s\n' 'faa6133088ef4485fa74a80a7a560448428d1982ba5f3abfea0ab753797fc7b5  deploy/install-traffic-worker.sh' '26c13c6101f30c07cd520795aa4d188ff09fccbddcdd57a96251d924fdc1db3c  scripts/traffic_worker.py' | sha256sum -c --strict -; sh deploy/install-traffic-worker.sh --remove)
```
