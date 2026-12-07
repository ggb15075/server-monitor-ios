# 网页路由管理与 NextTrace 采集

网页线路管理 1.3.0 将调度、探测和显示分开：面板负责派发固定能力任务、保存结果和展示；各 VPS 的路由采集服务调用 NextTrace，采集真实回程。App 暂时保持 1.2.0，本次不发布 App 改版。

## 使用方式

- 首页“检测全部线路”：为所有节点排队检测去程和回程。
- 节点卡片及详情“立即检测”：只检测该节点的两个方向。
- “刷新结果”：读取当前进度和已保存的报告。
- “查看逐跳路由”：展开 TTL、IP / 主机名、ASN / 网络、地区和延迟；超时记录保留。
- 自动检测由面板主控统一按 **Asia/Shanghai（UTC+8）每天 08:00** 派发。与 VPS 的系统时区无关，不添加随机延迟。节点约每 15 秒领取任务，主控去程顺序执行，完成时间取决于队列和网络响应。

手动检测需要 Komari 管理员登录会话或管理员 API Key；普通访问者仅能查看其有权查看的结果。连续点击和同一天的自动派发复用同节点、同方向的在途任务。日程标记和队列保存在主控 SQLite 数据库，重启不重复派发同一天的任务。若主控在当天 08:00 后恢复，则补派当天尚未派发的一轮。

## 真实测量方向和目标

**去程：中国大陆测点 → VPS。** 当前是面板 VPS 所在的阿里云上海单测点，页面明确注明来源。它不能代表电信、联通、移动各自的去程，也不会通过反转回程生成去程。主控从节点当前的公网 IPv4 取得目标，采集过程中地址变化时不保存旧目标结果。

**回程：VPS → 北京三网目标。** 每个 VPS 在本机运行 NextTrace 1.7.6，当前固定 IPv4 目标为：

| 目标运营商 | IPv4 |
| --- | --- |
| 电信 | 219.141.140.10 |
| 联通 | 202.106.195.68 |
| 移动 | 221.179.155.161 |

本轮为 ICMP traceroute，每目标最多 150 秒、最多 30 跳、每跳 2 个样本。NetQuality 当前的完整路由模式使用另外的域名目标和 TCP 80 探测，因此本系统与它并非完全相同的测试。比较结果时，需要对齐发起服务器、目标 IP、协议、时间和 IP 版本。旧广东目标的历史 / 在途报告仍接受，但新 worker 的检测使用上表北京目标。

## 显示与判定

报告保留每跳 IP、ASN、机构、地区、主机名、RTT 和成功状态，最多 90 条响应记录。NextTrace JSON 的 RTT 数值是纳秒，采集端转换为毫秒。私有地址跳点可显示，但其 ASN 不作为骨干线路依据；Geo 对应 IP 不匹配时不采用其标注。

路径摘要仅合并相邻重复 ASN，保留 `A → B → A` 和同 TTL 的多个响应。支持 NTT、Level3 / Lumen、Cogent 等上游以及国内骨干名称；未收录 ASN 仍显示其编号和实测机构。以下名称只说明观察到的网络类别：

| ASN | 名称 |
| --- | --- |
| AS2914 | NTT |
| AS3356 | Level3 / Lumen |
| AS4809 | CN2（GT / GIA） |
| AS36678 | CTGNet / CTG |
| AS4134 | ChinaNet / 163 |
| AS9929 | CUII / 9929 |
| AS10099 | CUG |
| AS4837 | China169 / 4837 |
| AS58807 | CMIN2 / CMI2 |
| AS58453 | CMI |

单凭 AS4809 无法区分商业 CN2 GT / GIA 套餐。目标运营商也不决定承载骨干。未到达目标时仍展示实际可见跳点，并标注“未确认到达目标”；中间跳不响应不等于业务线路中断。过旧报告提示重测，检测失败不生成虚构线路。

## 现有 VPS 一次升级

面板无法通过已禁用远程控制的 Komari Agent 安装新服务。此类节点需要管理员在 VPS 上执行一次固定升级脚本，此后通过出站 HTTPS 轮询领取任务，无需再开放远程命令或入站端口。

从经过核验的源代码目录升级已有节点：

```sh
sudo sh deploy/upgrade-route-worker.sh --source-dir /path/to/server-monitor-ios
```

独立下载脚本也可使用；它校验固定版本采集器、worker 和单位模板的 SHA256。脚本复用本机 `/opt/yunshao-agent/config.json` 和已有 NextTrace，备份旧路由文件，停用旧的 `yunshao-route.timer`，启用 `yunshao-route-worker.service`。不注册新节点、不更换身份或指标服务配置。

新增 VPS 的 `deploy/install.sh` 已包含 worker 的安装。每个节点只持有自己的 Agent token，不持有面板管理员 Key。检查：

```sh
systemctl status yunshao-route-worker.service
journalctl -u yunshao-route-worker.service --since '20 minutes ago'
```

## 主控升级与接口

已有本项目 VPS 主控可从核验过的源码目录运行：

```sh
sudo python3 deploy/update-route-web.py --source-dir /path/to/server-monitor-ios
```

升级器会先备份旧主控代码、网页资源、Caddy 配置及节点备注到私有目录，再更新同源接口、主控 systemd 服务及网页资源版本。保留 Komari 本身及当前指标 Agent。

主控只监听 `127.0.0.1:25776`，由同一个 HTTPS 站点转发：

| 接口 | 用途与身份 |
| --- | --- |
| GET `/api/yunshao/routes/status?uuid=…` | 当前调用方可见节点的任务、08:00 日程和采集服务接入状态 |
| POST `/api/yunshao/routes/run` | 管理员手动排队；`{uuid,direction:"both"}` 或 `{all:true,direction:"both"}` |
| POST `/api/yunshao/routes/poll` | 节点使用自己的 token 领取固定回程任务 |
| POST `/api/yunshao/routes` | 节点上传报告及可选 `job_id`；只更新自己的回程 |
| POST `/api/yunshao/routes/job-result` | 节点报告固定任务失败；原始异常与凭据不反射给前端 |

任务仅包含 ID 和方向，不下发 Shell、目标地址或程序参数。浏览器的管理员权限交给 Komari 使用真实入站 Cookie / Bearer 校验，禁止借用主控 Key 授权。跨站手动派发会被拒绝。

领取租约 15 分钟，重复领取返回同一任务而不延长租约。完成结果先保存在节点私有 pending 文件；上传失败重传结果，不重复探测。已成功提交重交保持幂等，过期结果不能覆盖新任务。离线未领取任务在 24 小时后失败。任务 / 检测事件保留 90 天；网页展示当前双向报告和任务进度，本轮未提供历史报告浏览器。

主控通过单一写入器合并 Komari `public_remark` 中的双向报告，仅修改该字段，保留现有用户备注和另一方向。机器协议继续使用 schema 1 与旧 markers，新增加 `hops`；完整报告限 256 KiB，不在 Markdown 再复制逐跳表。

## 验证

```sh
python3 -m unittest discover -s scripts/tests -v
node --test scripts/tests/routes_web.test.mjs
```

CI 对 Linux shell、注册与指标服务、调度时区、任务恢复、权限隔离、租约提交、逐跳数据和网页 DOM 进行验证。实际网络结果依赖探测目标、路由器响应和 NextTrace 的 ASN / 地理标注服务。
