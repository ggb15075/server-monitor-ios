# 网页路由管理与 NextTrace 采集

线路管理将调度、探测和显示分开：面板负责派发固定能力任务、保存结果和展示；各 VPS 的路由采集服务调用 NextTrace，采集真实回程。本次将回程升级为四目标详细 TCP 模式；既有 v1.5.1 App 发布保留，源码显示支持随下一次 App 构建提供。

## 使用方式

- 首页“检测全部线路”：为所有节点排队检测去程和回程。
- 节点卡片及详情“立即检测”：只检测该节点的两个方向。
- “刷新结果”：读取当前进度和已保存的报告。
- “查看逐跳路由”：展开 TTL、IP / 主机名、ASN / 网络、地区和延迟；超时记录保留。
- 自动检测由面板主控统一按 **Asia/Shanghai（UTC+8）每天 08:00** 派发。与 VPS 的系统时区无关，不添加随机延迟。节点约每 15 秒领取任务，主控去程顺序执行，完成时间取决于队列和网络响应。

手动检测需要 Komari 管理员登录会话或管理员 API Key；普通访问者仅能查看其有权查看的结果。连续点击和同一天的自动派发复用同节点、同方向的在途任务。日程标记和队列保存在主控 SQLite 数据库，重启不重复派发同一天的任务。若主控在当天 08:00 后恢复，则补派当天尚未派发的一轮。

## 真实测量方向和目标

**去程：中国大陆测点 → VPS。** 当前是面板 VPS 所在的阿里云上海单测点，页面明确注明来源。它不能代表电信、联通、移动各自的去程，也不会通过反转回程生成去程。主控从节点当前的公网 IPv4 取得目标，采集过程中地址变化时不保存旧目标结果。

**回程：VPS → 上海电信 / 北京三网目标。** 升级后的 worker 在各 VPS 本机运行 NextTrace 1.7.6，使用以下四个固定域名；报告同时记录目标城市、域名和成功解析出的 IPv4：

| 城市 | 目标运营商 | 固定域名 |
| --- | --- | --- |
| 上海 | 电信 | `sh-ct-v4.ip.zstaticcdn.com` |
| 北京 | 电信 | `bj-ct-v4.ip.zstaticcdn.com` |
| 北京 | 联通 | `bj-cu-v4.ip.zstaticcdn.com` |
| 北京 | 移动 | `bj-cm-v4.ip.zstaticcdn.com` |

详细模式固定使用 **IPv4、TCP 80、queries 8、psize 1400**，NextTrace API 提供逐跳 ASN / 地理标注；每目标最多 150 秒、最多 30 跳。这些目标与参数用于接近用户 NodeQuality / NetQuality 详细报告的检测条件；比较结果仍需对齐发起服务器、实际目标 IP、协议、时间和 IP 版本，不能保证不同时间的路径相同。域名解析失败时保留失败信息与未确认到达状态，不生成目标 IP。

CLI 的默认 `legacy` 模式继续使用北京三个固定 IPv4（`219.141.140.10`、`202.106.195.68`、`221.179.155.161`），以 ICMP、每跳 2 个样本采集，便于现有独立调用兼容。新 worker 明确选择 `detailed`；面板仍接受旧北京 / 广东目标的历史或在途报告。手动诊断时可使用 `python3 scripts/detect_routes.py --nexttrace /path/to/nexttrace --profile detailed`。

## 显示与判定

报告保留每跳 IP、ASN、机构、地区、主机名、RTT 和成功状态；详细模式每条路径最多保留 30 跳 × 8 个样本（240 条响应记录），兼容模式最多 90 条。NextTrace JSON 的 RTT 数值是纳秒，采集端转换为毫秒。私有地址跳点可显示，但其 ASN 不作为骨干线路依据；Geo 对应 IP 不匹配时不采用其标注。

路径摘要仅合并相邻重复 ASN，保留 `A → B → A` 和同 TTL 的多个响应。支持 NTT、Level3 / Lumen、Cogent 等上游以及国内骨干名称；未收录 ASN 仍显示其编号和实测机构。以下名称只说明观察到的网络类别：

| ASN | 名称 |
| --- | --- |
| AS2914 | NTT |
| AS3356 | Level3 / Lumen |
| AS4809 | CN2（GT / GIA 未区分） |
| AS36678 | CTGNet / CTG |
| AS4134 | ChinaNet / 163 |
| AS9929 | CUII / 9929 |
| AS10099 | CUG |
| AS4837 | China169 / 4837 |
| AS58807 | CMIN2 / CMI2 |
| AS58453 | CMI |

成功响应的公网跳点带有 AS4809 时，显示 **CN2 · 实测 ASN**（`observed_asn`）。成功响应的公网跳点缺少 ASN、数据源 organization 明确含独立 CN2 标记时，显示 **CN2 · 数据源标注**（`provider_annotation`）。未满足该条件且成功响应的 `59.43.*` 公网跳点缺少 ASN 时，显示 **CN2 · 地址段推断**（`address_inferred`）；它不会向实测 ASN 列表补写 AS4809，已有其他 ASN 的地址也不升级为 CN2 证据。主控根据逐跳数据重新推导证据，不信任节点提交的线路名称或分类文字。

单凭 AS4809 或 `59.43.*` 地址段均无法区分商业 CN2 GT / GIA 套餐；本功能不声称购买了 GIA / GT。目标运营商也不决定承载骨干。未到达目标时仍展示实际可见跳点，并标注“未确认到达目标”；中间跳不响应不等于业务线路中断。过旧报告提示重测，检测失败不生成虚构线路。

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
| GET `/api/yunshao/routes/reports/{report_id}` | 当前调用方可见节点的完整移动端 HTML 报告；报告链接 24 小时有效，过期返回 410 |
| GET `/api/yunshao/routes/reports/{report_id}/data` | 当前调用方可见节点的完整结构化 JSON 报告；与 HTML 报告使用同一过期和可见性规则 |
| POST `/api/yunshao/routes/reports/{report_id}/revoke` | 管理员撤销该任务的所有报告链接；必须同源发起，撤销后返回 410 |
| POST `/api/yunshao/routes/run` | 管理员手动排队；`{uuid,direction:"both"}` 或 `{all:true,direction:"both"}` |
| POST `/api/yunshao/routes/poll` | 节点使用自己的 token 领取固定回程任务 |
| POST `/api/yunshao/routes` | 节点上传报告及可选 `job_id`；只更新自己的回程 |
| POST `/api/yunshao/routes/heartbeat` | 节点仅为自己的运行中回程任务上报阶段和进度、续租；终态不能复活 |
| POST `/api/yunshao/routes/job-result` | 节点报告固定任务失败；原始异常与凭据不反射给前端 |

任务仅包含 ID 和方向，不下发 Shell、目标地址或程序参数。浏览器的管理员权限交给 Komari 使用真实入站 Cookie / Bearer 校验，禁止借用主控 Key 授权。跨站手动派发会被拒绝。

领取租约 15 分钟，重复领取返回同一任务而不延长租约；新 worker 每 30 秒通过 `/heartbeat` 续自己的运行中任务，阶段与进度受白名单限制，任务硬截止 45 分钟。完成结果先保存在节点私有 pending 文件；上传失败重传结果，不重复探测。已成功提交重交保持幂等，过期结果不能覆盖新任务。离线未领取任务在 24 小时后失败。任务 / 检测事件保留 90 天；网页展示当前双向报告和任务进度，本轮未提供历史报告浏览器。

主控通过单一写入器合并 Komari `public_remark` 中的双向摘要，仅修改该字段，保留现有用户备注和另一方向。完整报告仍保存在本地主控任务库；任务完成后，状态接口为可见调用方提供不可猜的 `report_url`、JSON `report_data_url` 和 UTC 过期时间。报告读取必须继续通过面板会话或 Bearer 身份，并校验节点可见性；URL 中不放管理员密钥。HTML 报告为无外部资源的移动端页面，原始 worker 文本全部转义，报告默认 24 小时有效；状态刷新会为未撤销的历史报告续发新链接。机器协议继续使用 schema 1 与旧 markers，新增加 `hops`；完整报告限 256 KiB，不在 Markdown 再复制逐跳表。

## NodeQuality 完整报告

NodeQuality 完整检测使用官方 `https://run.NodeQuality.com` 脚本的四个默认模块，不将其结果转换成自制回程路径。现有 worker 通过 `/poll` 上报固定 `capabilities:["nodequality"]`；旧 worker 的轮询协议继续可用。仅近 15 分钟以现有节点身份声明该能力的节点可领取 `direction:"nodequality"`。手动检测可附带 `include_nodequality:true`，主控按节点能力额外排队。08:00 双向线路日程保持原样，不新增自动全量检测。

状态的 `jobs` 保留原去/回程任务；新增 `nodequality_available`、`full_report_job`、`full_report` 与 `full_reports`。`full_reports` 为可见节点各自最新成功完整报告引用；`full_report` 为当前节点或可见范围最新一份，`full_report_job` 则是最新任务状态，允许新任务进行时继续查看上一份完成报告。每份已完成报告的 `official_report_url` 提供其原始官方地址，严格限定 HTTPS、`nodequality.com` 和 `/r/` 后 32 位字母数字；无效地址不提供入口。网页现有完整报告入口直接跳转该地址，App 在内置网页中直接显示同一官方原始报告。App 竖屏先按报告完整宽度布局，再缩放原生网页视图以适配屏幕；横屏恢复原始比例并支持横向浏览。为避免桌面容器裁切，仅调整报告滚动容器的展示宽度，保留官网正文和交互。官方链接不依赖本地 24 小时链接有效期；撤销报告后不再提供入口。展示原始网页时保留官网 JavaScript、样式和资源，不注入面板令牌。

节点仅向 POST `/api/yunshao/routes/nodequality/report` 上传 `{token,job_id,report}`。JSON响应仍为 `{status:"success",report:{schema:1,kind:"nodequality",job,node,report}}`，最内层 `report` 完整保存官方四个原JSON、原log、脚本/ZIP SHA、实际上传响应与官方链接，以及所有未知字段。`module_status` 只说明文件可用、缺失或无效，不代替模块原始检测结论。完整报告不会写入或覆盖现有 `public_remark` 线路摘要。旧本地 NodeQuality HTML 地址经鉴权、节点可见性、撤销与有效期校验后以 302 跳到官方原始报告；`/data` 继续供归档兼容，网页和 App 展示均直接使用官方网页。

完整检测是固定能力，不接受远端命令、目标、脚本URL或程序参数。worker在执行前保存任务标记，结果持久化后才上传；网络失败仅重传同一报告，进程中断不自动重测。同一节点已有回程或完整检测运行时不启动第二个worker检测。完整任务硬截止独立设为 2 小时，30 秒心跳维持 15 分钟租约；到硬截止后心跳不能延长。collector紧凑UTF-8 JSON上限24 MiB，HTTP请求上限32 MiB，超限整体拒绝而不截断；原有线路报告仍限256 KiB。collector的ZIP压缩/解压总量各限16 MiB，单JSON/log限8 MiB。

升级已有worker时，除原依赖外需同目录放置新 `scripts/nodequality_report.py` 与更新的 `scripts/route_worker.py`；主控需要更新 `scripts/route_jobs.py` 和 `scripts/route_hub.py`。保持现有 Agent 身份、配置、服务与 NextTrace。不能只更新worker而漏发collector，也不能把完整检测派给其余尚未声明能力的节点。

官方完整脚本需要 root 安装检测依赖并写入系统目录，现有 `yunshao-route-worker.service` 必须同步移除 `NoNewPrivileges=true`、`ProtectHome=true`、`ProtectSystem=strict` 三项限制；保留现有服务名、身份、ExecStart、`PrivateTmp=true` 与 `UMask=0077`。这是现有worker单位的最小更新，需要 daemon-reload 和重启该worker；不重装 Agent，不修改 `AGENT_UNIT` 或原独立 `ROUTE_UNIT`。新公开安装包使用独立 `worker-v154` 路径，保留旧 `worker-v152` 产物。

## 验证

```sh
python3 -m unittest discover -s scripts/tests -v
node --test scripts/tests/routes_web.test.mjs
```

CI 对 Linux shell、注册与指标服务、调度时区、任务恢复、权限隔离、租约提交、逐跳数据和网页 DOM 进行验证。实际网络结果依赖探测目标、路由器响应和 NextTrace 的 ASN / 地理标注服务。


固定同源模块、完整 vendor 安装、不可变下载包及回滚说明见 [1.5.2 升级](UPGRADE-V152.md)。
