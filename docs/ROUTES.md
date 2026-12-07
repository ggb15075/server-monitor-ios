# 去程与回程线路

云哨 1.2.0 在节点首页和详情分别显示**去程**、**回程**。每块保留自己的检测时间、来源、IPv4 目标和到达状态，按真实路径中的 ASN 显示线路名称。商家标签、节点名称和延迟不参与识别。

| ASN | 运营商 | 线路名称 | 网络类别 |
| --- | --- | --- | --- |
| AS58807 | 中国移动 | CMIN2 / CMI2 | 精品 |
| AS58453 | 中国移动 | CMI | 普通 |
| AS4809 | 中国电信 | CN2（GT / GIA） | 精品 |
| AS36678 | 中国电信 | CTGNet / CTG | 精品 |
| AS4134 | 中国电信 | ChinaNet（163 骨干网） | 普通 |
| AS9929 | 中国联通 | CUII（A 网） | 精品 |
| AS10099 | 中国联通 | CUG | 精品 |
| AS4837 | 中国联通 | China169（骨干网） | 普通 |

“精品 / 普通”是该 ASN 对应的网络类别。AS4809 可以确认观察到 CN2，单凭 ASN 不能区分 GT 与 GIA，也不能保证整条路径的商业套餐。全部已收录骨干按观察顺序保留，例如 AS10099 CUG → AS9929 CUII → AS4134 ChinaNet。这个顺序无法还原未响应的中间跳。

## 两个方向的来源

**去程：中国大陆测点 → VPS。** 当前使用国内面板服务器作为单一测点，来源注明“国内面板 · 阿里云上海（单测点）”。它只代表该测点到 VPS 的路径，不能等同于电信、联通、移动三网去程。每五分钟发现新增节点，每台主机默认每 24 小时刷新。面板检测自身公网 IP 的结果为本机路径，不能代表外部国内用户。

**回程：VPS → 中国大陆目标。** 保留每天北京时间 04:30–04:45 的采集，三个固定 IPv4 目标分别为电信 202.96.134.133、联通 210.21.196.6、移动 211.136.192.6。目标运营商和承载骨干可能不同；到电信目标可以经过联通 CUG / CUII。

两个方向独立采集，不通过反转另一方向生成结果。固定使用 NextTrace 1.7.6，每目标最多 150 秒、30 跳。只采纳成功响应的公网 IPv4 跳点及匹配的 Geo.asnumber。未到达目标仍可显示可见网段，同时注明“未确认到达目标”。没有报告的方向显示未检测，超过 48 小时提示待重测。

## 面板中枢部署

scripts/route_hub.py 仅监听 127.0.0.1:25776，使用面板本地管理凭据，通过 Komari API 合并两方向报告，只更新节点 public_remark。管理 API Key 不下发给 VPS；回程上传仍使用各节点自己已有的 Agent token。

1. 将 scripts/route_hub.py 与 scripts/detect_routes.py 安装到 /opt/yunshao-route-hub/。
2. 在 /etc/yunshao-route-hub/credentials.json 保存 {"apiKey":"你的面板 API Key"}，设为 root 所有、权限 0600。不要把密钥放在命令行。
3. 复制 deploy/yunshao-route-hub.service 到 systemd，核对数据库、NextTrace 路径与测点来源。
4. 将 deploy/route-hub.caddy 的内容放入现有 Komari HTTPS 站点默认 handle 之前。验证 Caddy 配置后平滑重载。
5. 启用 yunshao-route-hub.service，检查本地 /health、服务日志及实际节点报告。

新接口 /api/yunshao/routes 接收 {token,report}。兼容中继 /api/clients/v2/rpc 识别旧检测器的线路 agent.basicInfo 上报，合并最新去程和用户其它备注；普通 Agent RPC 原样透传。现有 VPS 无需重新注册或重装 Agent。报告上传失败时不能降级为覆盖另一方向。

官方 Agent 使用的查询参数鉴权、gzip 请求仍由 Caddy 直接送往 Komari；中继只接收不含查询参数及 Content-Encoding 的原检测器 JSON，保持原指标链路。

## 网页主题线路区块

Komari 默认主题未直接显示公开备注时，可通过自定义 HTML 加载 `assets/routes.js` 与 `assets/routes.css`。将两文件部署到同站点静态路径，例如 `/yunshao-routes/routes.js`、`/yunshao-routes/routes.css`，并在面板的 custom_body 中加入同源样式和 defer 脚本。网页使用当前登录会话读取数据，不嵌入管理员 Key。首页每个节点卡片及详情都显示去程与回程；原始监控和图表继续由 Komari 负责。

新 VPS 继续使用原接入命令。面板公开安装器中的 detect_routes.py 和文件摘要必须同步更新。独立源码安装器固定版本为 agent-v1.1.0；目标面板需先部署本中枢。更新线路功能不修改节点 token、价格、到期日、流量额度或监控历史。

## 数据兼容与手动检测

回程使用 [yunshao-route-v1] 与对应关闭标记；去程使用 [yunshao-forward-v1] 与对应关闭标记。两份 JSON 均为 schema 1，包含 checked_at、direction、ip_version 和 paths；路径包含 carrier、label、evidence、target、reached_target 和可选 source。

App 根据 evidence 映射线路，两个方向独立解析，旧回程报告仍然有效。网页公开备注展示两块可读表格，原始 JSON 折叠保存。

回程手动重测：

```sh
sudo systemctl start yunshao-route.service
sudo systemctl status yunshao-route.service --no-pager
```

去程由面板中枢持续调度。立即重测时先停止服务，再以同样本地参数运行 route_hub.py --once --force，完成后启动服务，避免两个进程并发写入。
