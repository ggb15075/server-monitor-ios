# 已有 VPS 升级到云哨 1.5.0

这条命令用于已经接入当前面板、装有云哨 Agent 和 NextTrace 的 Linux VPS。分别登录其余服务器，用 **root** 执行同一条命令即可。面板地址从本机 `/opt/yunshao-agent/config.json` 读取，无需重新输入节点 Token、自动发现密钥或面板管理员 Key。

升级后，节点继续执行面板下发的线路任务，并独立轮询 IPPure 属性任务。长时间 NextTrace 检测不会阻塞住宅属性、广播标志和 IPPure 评分的采集；IPv4 / IPv6 分别检查。本版本仍由主控每小时北京时间整点调度 IP 质量、每天北京时间 08:00 调度线路检测。

## 一条命令

复制下面代码框中的整行，在每台已有 VPS 上执行一次：

```sh
(set -eu; test "$(id -u)" = 0 || { echo '请以 root 执行。' >&2; exit 1; }; umask 077; task_base=$(python3 -c 'import json;from urllib.parse import urlsplit;p=urlsplit(json.load(open("/opt/yunshao-agent/config.json",encoding="utf-8"))["endpoint"]);assert p.scheme=="https" and p.hostname and not p.username and not p.password and not p.query and not p.fragment,"现有面板地址必须为 HTTPS";print("https://"+p.netloc)'); task_tmp=$(mktemp -d /tmp/yunshao-update.XXXXXX); trap 'rm -rf -- "$task_tmp"' EXIT HUP INT TERM; curl --fail --location --silent --show-error --connect-timeout 15 --max-time 60 --proto '=https' --proto-redir '=https' "$task_base/yunshao-routes/worker-v150/upgrade.sh" --output "$task_tmp/upgrade.sh"; printf '%s  %s\n' '89cd9a276569ca1f36fe5c56d8a7a0aeab1719a253eb405b899459c45f9d76de' "$task_tmp/upgrade.sh" | sha256sum --check; sh "$task_tmp/upgrade.sh")
```

命令先将升级器下载到仅当前用户可访问的临时目录，校验固定 SHA-256，再执行。HTTPS 证书、下载、超时或校验失败时直接退出；不会执行下载不完整的脚本。临时目录在退出时清理。升级器继续下载并校验四个固定版本的 Python 文件，全部验证成功后才变更线路采集服务。

当前升级器 `upgrade.sh` 的 SHA-256：

```text
89cd9a276569ca1f36fe5c56d8a7a0aeab1719a253eb405b899459c45f9d76de
```

此命令绑定当前发布文件。以后发布新版本时，请使用对应版本的新命令；如果提示校验不匹配，应先核对发布版本，不要跳过校验。

## 成功后查看什么

首次成功会输出 `YUNSHAO_ROUTE_WORKER_UPGRADED` 和备份目录；已经是同一版本且服务状态正确时，会输出 `YUNSHAO_ROUTE_WORKER_ALREADY_CURRENT`。同一台服务器重复执行不会新增节点。

可以在 VPS 上检查两个服务：

```sh
systemctl is-active yunshao-agent.service yunshao-route-worker.service
```

两个结果均应为 `active`。然后在网页或 App 打开该节点的 IP 质量，执行一次“立即检测 IP”。IPPure 栏应从“等待节点升级”进入排队、采集或完成状态；有结果时会显示采集出口 IP、时间、住宅属性、广播标志和评分。节点网络或数据源失败会显示失败原因或过期旧值，不能把缺失值理解为“否”或 0 分。

## 升级涉及的文件与回滚

升级器复用现有节点身份和 NextTrace，仅更新 `/opt/yunshao-route/` 下的线路 worker、线路检测器、IPPure 采集器，以及 `yunshao-route-worker.service`。原指标 Agent 配置、节点 Token、已安装 NextTrace、远控设置与面板上的 Proxycheck Key均保持原值。旧的独立线路 timer 会停用，由常驻 worker 执行主控下发的任务。

变更前会把旧的三个 Python 文件、三个线路 unit 及其 enabled / active 状态保存在：

```text
/opt/yunshao-route/upgrade-backup-时间戳/
```

备份目录和状态文件仅 root 可读。文件写入采用原子替换；若启动新 worker 或服务操作失败，升级器会恢复旧文件与线路服务状态。`upgrade-state.json` 中的 `status` 为 `completed`、`rolled_back` 或 `rollback_failed`。如输出要求检查备份或回滚，请保留该目录并先查看服务状态与记录。

升级要求现有 Linux / systemd、`python3`、`curl`、`sha256sum`，以及可用的 HTTPS 面板连接；缺少配置或 NextTrace 时会退出，不会尝试重新注册。新服务器首次接入仍使用[新增 VPS 安装流程](DEPLOY-NAS.md#3-新增-vps-并一键接入)。
