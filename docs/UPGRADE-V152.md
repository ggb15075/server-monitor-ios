# 已有 VPS 升级到云哨 1.5.2

本版本配套 139 主控与 3T 实验节点。已有节点复用当前身份和 NextTrace 1.7.6，升级线路 worker、采集器和固定 NetQuality 回程模块。线路每天北京时间 08:00 自动排队，也可手动执行；IP 质量维持每小时调度。

## 一条命令

在已接入节点以 root 执行下面整行；该命令读取本机已有面板地址，下载不可变 `worker-v152` 包，不需要输入节点 Token 或面板管理员 Key：

```sh
(set -eu; test "$(id -u)" = 0 || { echo 'Run as root.' >&2; exit 1; }; umask 077; task_base=$(python3 -c 'import json;from urllib.parse import urlsplit;p=urlsplit(json.load(open("/opt/yunshao-agent/config.json",encoding="utf-8"))["endpoint"]);assert p.scheme=="https" and p.hostname and not p.username and not p.password and not p.query and not p.fragment,"Expected saved HTTPS panel endpoint";print("https://"+p.netloc)'); task_tmp=$(mktemp -d /tmp/yunshao-update.XXXXXX); trap 'rm -rf -- "$task_tmp"' EXIT HUP INT TERM; curl --fail --location --silent --show-error --connect-timeout 15 --max-time 60 --proto '=https' --proto-redir '=https' "$task_base/yunshao-routes/worker-v152/upgrade.sh" --output "$task_tmp/upgrade.sh"; printf '%s  %s\n' '0b48a40dd4d45cba1bc2c2bc46015e20df96b30b40e4af601cf0c0aa069f4d96' "$task_tmp/upgrade.sh" | sha256sum --check; sh "$task_tmp/upgrade.sh")
```

升级器 SHA-256：`0b48a40dd4d45cba1bc2c2bc46015e20df96b30b40e4af601cf0c0aa069f4d96`。不得跳过校验或用新文件覆盖已有 v150 包；旧版本命令仍绑定旧包。

## 模块与结果

回程直接调用固定 NetQuality commit `709e7670e9b2c8be7fa6cfbfb1d606c789dd5ad9` 的原样 `nexttrace_route` 函数。四个固定目标使用 IPv4 TCP 80、queries 8、psize 1400。安装包包含 `netquality_route.py` 及 `vendor/netquality/{nexttrace_route.sh,LICENSE,UPSTREAM.json}`，下载时逐一核对固定 SHA-256，安装时再次核对 vendor 与许可证来源记录。

报告保留原始 ASN。AS4809 为实测 CN2；公网成功跳点在缺失 ASN 且提供方明确标注 CN2 时显示“CN2 · 数据源标注”；只有 `59.43.*` 地址证据时显示“CN2 · 地址段推断”。实测 AS4134 仍并列展示。上游把 59.43 强制写成 AS4809 的后处理不执行。

每目标整进程组最多 600 秒，任务硬截止 45 分钟；worker 每 30 秒心跳续租。采集过程重启会报告中断而不重测，已有 pending 仅重传。新任务期间保留上一份报告。

## 备份与验证

源码包可先只读验证：

```sh
sh deploy/upgrade-route-worker.sh --source-dir /path/to/server-monitor-ios --source-check-only
```

该模式校验 Python 模块、vendor 完整性和 unit 模板，不停启服务或写安装目录。正式升级在 `/opt/yunshao-route/upgrade-backup-时间戳/` 保存旧模块、vendor 嵌套路径、三个线路 unit 及 enabled / active 状态；启动失败时原子恢复。旧身份配置、指标 Agent 和 NextTrace 不变。

升级后检查 `yunshao-route-worker.service` 为 active，备份 `upgrade-state.json` 为 completed，再由面板触发一次手动回程并核对四目标报告、collector 来源和逐跳证据。主控发布器 `deploy/update-ip-quality.py` 的 `--check-only` 预览本轮所有安装映射；已存在且字节不一致的 `worker-v152` 文件会拒绝覆盖。新服务器安装入口为 `/yunshao-routes/worker-v152/install.sh`，旧安装目录保留兼容。
