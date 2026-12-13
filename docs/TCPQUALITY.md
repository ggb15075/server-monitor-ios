# 云哨三网质量

首页的实时延迟色块沿用 Komari 探测历史。新增的三网摘要显示最近一次 IPv4 大包检测的结果。两个来源的采集时间、目标及采样方式可能不同。

在节点的「网络详情 → 三网质量」查看报告。绿色表示探测包全部收到，黄色表示丢包率大于 0 且不超过 20%，红色表示超过 20%。失败、跳过或缺失的数据不能计入零丢包。某次发包后没有任何响应时，丢包率为 100%，平均延迟留空。TcpQuality 的线路名称按原标注显示，单次探测不能证明运营商商业套餐，也不能据此判断实际业务连接的 TCP 重传率。

## 调度与存储

- 管理员可单独提交三网检测。主控按北京时间 09:00 和 21:00 排队，若服务中断，仅在相应小时内补派。08:00 单独调度 NodeQuality 完整报告。两者在同一节点串行运行，IP 质量可独立刷新。
- 仅向最近 15 分钟申报 `tcpquality` 能力的节点派发。原有完整报告排除名单只影响 NodeQuality。三网任务租约 15 分钟，硬截止 45 分钟。旧节点或缺少依赖的节点会显示不可用。
- 每次成功结果保存在主控原有 SQLite 任务表中，随任务保留 90 天。重新检测排队、运行或失败时保留上次成功结果。当前客户端展示最新成功报告，历史曲线不属于本版。不会覆盖公开备注或 NodeQuality 完整报告。
- 使用 [TcpQuality](https://github.com/ibsgss/TcpQuality) 的 IPv4 大包模式，关闭排行上传。保留校验过的 NextTrace 二进制供其内部标注线路。采集时仍会访问上游下载地址、节点目录、归属服务和测点，会消耗流量。节点在本地处理 CSV，只向云哨上报结果字段，排除目标地址、域名和原始日志。

## 现有环境升级

先在测试环境检查主控备份和节点网络权限。主控使用已审核源码中的 deploy/update-route-web.py 更新，其他 Linux VPS 使用同一份源码中的 deploy/upgrade-route-worker.sh --source-dir 并指定源码根目录。升级会变更服务、安装依赖或重新加载服务配置。先验证一台节点的手动任务和报告，再按需逐台升级。旧 worker 不会接收三网任务。App 的原生界面需要重新构建安装。

## 协议

接口前缀为 `/api/yunshao/routes`，新版字段独立于 NodeQuality，客户端兼容未返回这些字段的旧主控。

- GET /status 可带 uuid。tcpquality_available 为可领取任务的可见节点 ID 列表。tcpquality_jobs 和 tcpquality_reports 分别按节点返回最新任务与最近成功报告。tcpquality_schedule.next_run_at 是 UTC 时间。
- POST /run 传入 direction 为 tcpquality 及 uuid，或 all 为 true。浏览器沿用同源校验。调用方须具备管理员权限。
- 采集端通过 /poll 申报能力，以 /heartbeat 和 /job-result 维护任务，使用 /tcpquality/report 提交已有 token、job_id 和 report。时间字段为带时区的 checked_at。每项 rows 包含 province、carrier、route、status、sent、received、loss_pct 和 rtt_ms。
- 只接受合法的省份与运营商组合，禁止重复测点，拒绝不匹配的计数、超出任务时间窗的测量和跨节点提交。重复上传已完成的同一任务不会改写报告。
