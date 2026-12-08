import Foundation

/// Used only after the user explicitly selects 演示模式. Never used as a network fallback.
enum DemoData {
    /// CI preview for the two independent evidence types; never used for live nodes.
    static var cn2EvidenceMeasurement: RouteMeasurement? {
        let time = ISO8601DateFormatter().string(from: Date())
        let hops: [[String: Any]] = [
            ["ttl": 6, "ip": "59.43.182.85", "organization": "中国电信/CN2", "success": true, "rtt_ms": 128.2],
            ["ttl": 7, "ip": "202.97.1.1", "asn": "AS4134", "organization": "中国电信", "success": true, "rtt_ms": 132.1]
        ]
        let path: [String: Any] = [
            "carrier": "电信（示例）", "target": "sh-ct-v4.ip.zstaticcdn.com", "target_city": "上海",
            "target_hostname": "sh-ct-v4.ip.zstaticcdn.com", "reached_target": false,
            "source": "VPS 本机 · 演示数据", "hops": hops
        ]
        let payload: [String: Any] = [
            "schema": 1, "checked_at": time, "direction": "VPS → 中国大陆（回程）· 演示示例",
            "ip_version": "IPv4", "probe_mode": "detailed", "protocol": "TCP", "queries": 8, "packet_size": 1400,
            "paths": [path]
        ]
        guard let data = try? JSONSerialization.data(withJSONObject: payload) else { return nil }
        let block = RouteReportParser.openingMarker + String(decoding: data, as: UTF8.self) + RouteReportParser.closingMarker
        return RouteReportParser.parse(block)?.returnRoute
    }

    static func routeStatus(nodeID: String) throws -> RouteStatusResponse {
        let time = ISO8601DateFormatter().string(from: Date())
        let jobs: [[String: Any]] = ["forward", "return"].map { direction in
            ["id": "demo-\(direction)", "uuid": nodeID, "direction": direction, "status": "succeeded",
             "trigger": "manual", "created_at": time, "finished_at": time,
             "report_id": "demo-\(direction)", "report_url": "/api/yunshao/routes/reports/demo-\(direction)",
             "report_expires_at": ISO8601DateFormatter().string(from: Date().addingTimeInterval(86400))]
        }
        let payload: [String: Any] = ["status": "success", "can_run": false, "jobs": jobs,
            "worker_last_seen": time, "schedule": ["timezone": "Asia/Shanghai", "daily_at": "08:00", "enabled": true]]
        return try KomariClient.decodeDiagnostic(RouteStatusResponse.self, data: JSONSerialization.data(withJSONObject: payload))
    }

    static func routeReportHTML(direction: String) -> String {
        let title = direction == "forward" ? "去程线路报告" : "回程线路报告"
        return #"""
        <!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><style>
        :root{color-scheme:light}*{box-sizing:border-box}body{margin:0;background:#f2f2f7;color:#1c1c1e;font:15px -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif}main{max-width:680px;margin:0 auto;padding:18px 16px 34px}.eyebrow{color:#7a7a80;font-size:12px}.title{font-size:25px;font-weight:700;margin:4px 0 16px}.card{background:#fff;border-radius:18px;padding:16px;margin:12px 0;box-shadow:0 1px 3px #0000000d}.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}.item{background:#f7f7fa;border-radius:12px;padding:11px}.label{color:#7a7a80;font-size:11px}.value{font-weight:650;margin-top:4px}.ok{color:#0a9f72}.warning{color:#d97916}.hop{display:flex;gap:10px;align-items:flex-start;border-top:1px solid #ededf0;padding:11px 0}.hop:first-child{border-top:0}.ttl{color:#7a7a80;min-width:24px}.mono{font-family:ui-monospace,Menlo,monospace;font-size:13px;word-break:break-all}.muted{color:#7a7a80;font-size:12px;line-height:1.5}</style></head><body><main><div class="eyebrow">演示数据 · 云哨线路检测</div><div class="title">\#(title)</div><div class="card"><div class="grid"><div class="item"><div class="label">节点</div><div class="value">HHost.LA.China-Optimized</div></div><div class="item"><div class="label">状态</div><div class="value ok">检测完成</div></div><div class="item"><div class="label">协议</div><div class="value">IPv4</div></div><div class="item"><div class="label">报告</div><div class="value">仅供界面预览</div></div></div></div><div class="card"><div class="label">摘要</div><p class="value">演示数据，不代表真实线路或当前节点状态。</p><p class="muted">完整版本会在这里展示运营商、ASN、延迟、丢包、CN2 证据和每一跳路径。</p></div><div class="card"><div class="label">逐跳路径（演示）</div><div class="hop"><div class="ttl">1</div><div><div class="mono">192.0.2.10</div><div class="muted">示例测点 · RTT 2.1 ms</div></div></div><div class="hop"><div class="ttl">2</div><div><div class="mono">192.0.2.11</div><div class="muted">AS4134 / 示例网络 · RTT 136.8 ms</div></div></div></div><p class="muted">报告内容由面板服务器保存并生成，App 只负责安全读取和显示。</p></main></body></html>
        """#
    }

    static func routeReportJob(direction: String = "return") -> RouteJob {
        if let jobs = try? routeStatus(nodeID: "demo-los-angeles").jobs,
           let job = jobs.first(where: { $0.direction == direction }) { return job }
        return RouteJob(id: "demo-\(direction)", uuid: "demo-los-angeles", direction: direction, status: "succeeded")
    }

    static func ipQuality(nodeID: String) throws -> IPQualityResponse {
        let time = ISO8601DateFormatter().string(from: Date())
        func source(_ name: String, data: [String: Any]) -> [String: Any] {
            ["status": "ok", "source": name, "checked_at": time, "last_success_at": time, "stale": false, "data": data]
        }
        let sources: [String: Any] = [
            "native": source("IPPure", data: ["score": 60, "residential": false, "broadcast": false, "ip": "192.0.2.1"]),
            "risk": source("Proxycheck", data: ["score": 0, "proxy": false, "vpn": false, "hosting": true, "type": "Hosting", "provider": "演示服务商"]),
            "geo": source("ipwho.is", data: ["country": "美国（演示）", "country_code": "US", "region": "加利福尼亚", "city": "洛杉矶", "asn": "AS4134", "isp": "演示 ISP", "organization": "示例机构"]),
            "network": source("RIPEstat", data: ["prefix": "192.0.2.0/24", "asns": ["AS4134"]]),
            "blacklist": ["status": "not_configured", "message": "演示 · 黑名单数据源尚未接入。"]]
        let payload: [String: Any] = ["status": "success", "can_run": false, "configured": ["proxycheck": true],
            "schedule": ["timezone": "Asia/Shanghai", "interval_seconds": 3600],
            "nodes": [nodeID: ["uuid": nodeID, "status": "completed", "checked_at": time, "last_success_at": time,
                "addresses": [["ip": "192.0.2.1", "version": 4, "status": "completed", "sources": sources]],
                "history": [["checked_at": time, "ip": "192.0.2.1", "message": "演示 · 首次 IP 质量检测已完成。"]]]]]
        return try KomariClient.decodeDiagnostic(IPQualityResponse.self, data: JSONSerialization.data(withJSONObject: payload))
    }

    static var nodes: [ServerNode] {
        let now = Date()
        return [
            ServerNode(id: "demo-los-angeles", name: "HHost.LA.China-Optimized", region: "US", os: "Debian 12",
                       cpuName: "AMD EPYC", tags: ["200 Mbps", "演示节点"], cpuCores: 2,
                       isOnline: true, lastSeen: now, cpuPercent: 0.7, memoryPercent: 11, diskPercent: 19, load1: 0,
                       uploadBytesPerSecond: 86, downloadBytesPerSecond: 651, totalUploadBytes: 547_000_000,
                       totalDownloadBytes: 2_250_000_000, uptimeSeconds: 14_400, memoryTotalBytes: 2_147_483_648,
                       diskTotalBytes: 42_949_672_960, tcpConnections: 37, udpConnections: 0,
                       ipv4: "192.0.2.1", ipv6: "2001:db8::1", price: 39, currency: "$", billingCycleDays: 365,
                       expiresAt: now.addingTimeInterval(352 * 86400), trafficLimitBytes: 400_000_000_000,
                       trafficLimitType: "sum", trafficUsedBytes: 2_797_000_000,
                       pings: [ping(id: "ct", name: "电信", base: 159, loss: 0), ping(id: "cu", name: "联通", base: 140, loss: 1.7), ping(id: "cm", name: "移动", base: 137, loss: 0)],
                       routeReport: RouteReport(
                           forward: RouteMeasurement(checkedAt: now, direction: "国内测点 → VPS · 示例", ipVersion: "IPv4", paths: [
                               RoutePath(carrier: "国内面板（示例）", label: "", evidence: ["AS4134", "AS4809"],
                                         target: "192.0.2.1", reachedTarget: true, source: "国内面板服务器 · 演示数据", hops: [
                                            RouteHop(ttl: 1, ip: "192.0.2.10", asn: "AS4134", organization: "演示电信测点", location: "中国 · 示例", success: true, rttMilliseconds: 2.1),
                                            RouteHop(ttl: 2, ip: "192.0.2.11", asn: "AS4809", organization: "演示 CN2 网络", location: "示例节点", success: true, rttMilliseconds: 136.8),
                                            RouteHop(ttl: 3, ip: "192.0.2.1", asn: nil, organization: nil, location: "美国 · 示例", success: true, rttMilliseconds: 159.2)
                                         ])
                           ]),
                           returnRoute: RouteMeasurement(checkedAt: now, direction: "VPS → 中国大陆（回程）· 示例", ipVersion: "IPv4", paths: [
                               cn2EvidenceMeasurement?.paths.first ?? RoutePath(carrier: "电信（示例）", label: "", evidence: [], target: "192.0.2.10", reachedTarget: false),
                               RoutePath(carrier: "联通（示例）", label: "", evidence: ["AS10099", "AS9929", "AS4837"], target: "198.51.100.10", reachedTarget: true),
                               RoutePath(carrier: "移动（示例）", label: "", evidence: ["AS58807"], target: "203.0.113.10", reachedTarget: true)
                           ]))),
            ServerNode(id: "demo-tokyo", name: "Tokyo · Edge 01", region: "JP", os: "Ubuntu 24.04", cpuName: "AMD EPYC",
                       tags: ["东京", "1 Gbps"], cpuCores: 4, isOnline: true, lastSeen: now,
                       cpuPercent: 18.4, memoryPercent: 42, diskPercent: 28, load1: 0.31,
                       uploadBytesPerSecond: 1_460_000, downloadBytesPerSecond: 580_000,
                       totalUploadBytes: 35_000_000_000, totalDownloadBytes: 87_000_000_000, uptimeSeconds: 10 * 86400,
                       memoryTotalBytes: 4_294_967_296, diskTotalBytes: 85_899_345_920, tcpConnections: 82, udpConnections: 7,
                       ipv4: "192.0.2.2", price: 5, currency: "$", billingCycleDays: 30,
                       expiresAt: now.addingTimeInterval(18 * 86400), trafficLimitBytes: 1_000_000_000_000,
                       trafficLimitType: "max", trafficUsedBytes: 87_000_000_000,
                       pings: [ping(id: "ct", name: "电信", base: 61, loss: 0), ping(id: "cu", name: "联通", base: 48, loss: 0), ping(id: "cm", name: "移动", base: 52, loss: 0)]),
            ServerNode(id: "demo-singapore", name: "Singapore · Backup", region: "SG", os: "Debian 12",
                       tags: ["备份节点"], cpuCores: 1, isOnline: false, lastSeen: now.addingTimeInterval(-1860),
                       memoryTotalBytes: 1_073_741_824, diskTotalBytes: 21_474_836_480)
        ]
    }

    static func history(nodeID: String) -> [MetricSample] {
        let now = Date()
        return (0..<60).map { (index: Int) -> MetricSample in
            let sampleIndex = Double(index)
            let time = now.addingTimeInterval(Double(index - 59) * 60.0)
            let cpu: Double = 12.0 + sin(sampleIndex * 0.45) * 7.0
            let memory: Double = 30.0 + sin(sampleIndex * 0.1) * 3.0
            let upload: Double = 500_000.0 + sin(sampleIndex * 0.28) * 350_000.0
            let download: Double = 250_000.0 + cos(sampleIndex * 0.18) * 150_000.0
            return MetricSample(id: "\(nodeID)-\(index)", time: time,
                                cpuPercent: cpu, memoryPercent: memory,
                                uploadBytesPerSecond: upload, downloadBytesPerSecond: download)
        }
    }

    private static func ping(id: String, name: String, base: Double, loss: Double) -> PingSeries {
        let now = Date()
        let samples = (0..<36).map { (index: Int) -> PingSample in
            let time = now.addingTimeInterval(Double(index - 35) * 60.0)
            let value: Double = loss > 0 && index == 24 ? -1.0 : base + sin(Double(index) * 0.6) * 8.0
            return PingSample(id: "\(id)-\(index)", time: time, value: value)
        }
        return PingSeries(id: id, name: name, kind: "icmp", latestMilliseconds: samples.last?.value,
                          lossPercent: loss, samples: samples)
    }
}
