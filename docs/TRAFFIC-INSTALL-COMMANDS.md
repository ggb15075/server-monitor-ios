# VPS 流量采集器通用命令

## 安装或续装

主控接收端升级到 1.7.0 后，在每台尚未上报的 VPS 的 root 终端执行同一条命令。已正常上报的机器和上海主控无需执行。在 Debian 12 或 13 上，需要已配置 HTTPS 的云哨 Agent、curl、iproute2、Python 3 和 systemd。采集器通过本机 Agent 配置识别节点，无需粘贴任何密钥。

如果旧版提示 `No vnStat sample after six minutes`，可直接运行下方命令。修正版按系统时区读取 vnStat，无需调整时区、卸载软件或重建数据库。已有正常安装会受到保护。

```sh
(set -eu; umask 077; [ "$(id -u)" = 0 ] || { echo "Run as root"; exit 1; }; d=$(mktemp -d); trap 'rm -rf -- "$d"' EXIT; cd "$d"; mkdir deploy scripts; url=https://raw.githubusercontent.com/ggb15075/server-monitor-ios/03f63ba8e47ee998e4b2340f9630295196ee557b; for f in deploy/install-traffic-worker.sh scripts/traffic_worker.py; do curl -qfsSL --proto '=https' --proto-redir '=https' --retry 2 --connect-timeout 15 --max-time 90 "$url/$f" -o "$f"; done; printf '%s\n' 'a20a3b2b8ccd1a81eee5fd8d70dbc43a4fc74588c2c11f1c4cb0aeb4a542fda5  deploy/install-traffic-worker.sh' '588143ec813ec9755107ed24bc2611b1354b67277ca013a928737995b614b519  scripts/traffic_worker.py' | sha256sum -c --strict -; sh deploy/install-traffic-worker.sh auto)
```

命令固定到[采集器提交 03f63ba8e4](https://github.com/ggb15075/server-monitor-ios/commit/03f63ba8e47ee998e4b2340f9630295196ee557b)，两个文件均通过 SHA-256 校验后才运行。脚本只自动选择唯一有设备映射的默认路由网卡。请核对打印的网卡名与商家计费口一致。存在歧义时会停止，确认后可将末尾的 `auto` 改为实际接口名。缺少 vnStat 时会通过 apt 安装，首次采样最多等待约六分钟。

如果持续提示 `sample age=…s`，请核对系统时间、vnstatd 的时区与数据库最后更新时间。正数表示样本早于当前时间，负数表示晚于当前时间。超过 900 秒或超前 120 秒以上的样本会被拒绝。

## 验收和移除

计时器每五分钟发送一次。若显示 `Traffic installation already exists`，先检查服务、网卡及文件改动，不要删除数据库重试。用下面的命令检查计时器、上一次运行结果和 vnStat 管理的接口。

```sh
systemctl is-active yunshao-traffic.timer && systemctl show yunshao-traffic.service -p Result -p ExecMainStatus && vnstat --dbiflist
```

正常应看到 `active`、`Result=success` 和 `ExecMainStatus=0`。用面板管理员身份进入云哨，刷新并打开该节点的「校准账期流量」。使用商家后台当前读数、正确单位、方向、结算时区和下次重置时间。详见[统计说明](TRAFFIC.md)。

需要卸载时在对应主机执行下面一行，仅移除本采集器，保留 vnStat 数据库、系统软件包和 Agent。文件被手工改过时会拒绝卸载。

```sh
(set -eu; umask 077; [ "$(id -u)" = 0 ] || { echo "Run as root"; exit 1; }; d=$(mktemp -d); trap 'rm -rf -- "$d"' EXIT; cd "$d"; mkdir deploy scripts; url=https://raw.githubusercontent.com/ggb15075/server-monitor-ios/03f63ba8e47ee998e4b2340f9630295196ee557b; for f in deploy/install-traffic-worker.sh scripts/traffic_worker.py; do curl -qfsSL --proto '=https' --proto-redir '=https' --retry 2 --connect-timeout 15 --max-time 90 "$url/$f" -o "$f"; done; printf '%s\n' 'a20a3b2b8ccd1a81eee5fd8d70dbc43a4fc74588c2c11f1c4cb0aeb4a542fda5  deploy/install-traffic-worker.sh' '588143ec813ec9755107ed24bc2611b1354b67277ca013a928737995b614b519  scripts/traffic_worker.py' | sha256sum -c --strict -; sh deploy/install-traffic-worker.sh --remove)
```
