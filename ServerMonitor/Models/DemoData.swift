import Foundation

/// Used only after the user explicitly selects 演示模式. Never used as a network fallback.
enum DemoData {
    static func routeStatus(nodeID: String) throws -> RouteStatusResponse {
        let time = ISO8601DateFormatter().string(from: Date())
        let full = fullReportReference(nodeID: nodeID, time: time)
        let payload: [String: Any] = ["status": "success", "can_run": false, "jobs": [[String: Any]](),
            "nodequality_available": true, "full_report": full, "full_report_job": full,
            "worker_last_seen": time, "schedule": ["timezone": "Asia/Shanghai", "daily_at": "08:00", "enabled": true]]
        var response = try KomariClient.decodeDiagnostic(RouteStatusResponse.self, data: JSONSerialization.data(withJSONObject: payload))
        if nodeID == "demo-los-angeles" {
            response.tcpqualityReports = [nodeID: tcpQuality]
            response.tcpqualityAvailable = [nodeID]
            response.tcpqualitySchedule = TCPQualitySchedule(dailyAt: ["09:00", "21:00"], enabled: true)
        }
        return response
    }

    private static func fullReportReference(nodeID: String, time: String) -> [String: Any] {
        ["id": "demo-nodequality", "uuid": nodeID, "direction": "nodequality", "status": "succeeded",
         "trigger": "manual", "created_at": time, "finished_at": time,
         "report_id": "demo-nodequality", "report_url": "/api/yunshao/routes/reports/demo-nodequality",
         "report_data_url": "/api/yunshao/routes/reports/demo-nodequality/data",
         "report_expires_at": ISO8601DateFormatter().string(from: Date().addingTimeInterval(86400))]
    }

    static func routeReportJob() -> RouteJob {
        // Retain the preview entry point; a complete report is never a return-route job.
        if let status = try? routeStatus(nodeID: "demo-los-angeles"), let job = status.fullReport { return job }
        return RouteJob(id: "demo-nodequality", uuid: "demo-los-angeles", direction: "nodequality", status: "failed")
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
                       pings: [ping(id: "ct", name: "电信", base: 159, loss: 0), ping(id: "cu", name: "联通", base: 140, loss: 1.7), ping(id: "cm", name: "移动", base: 137, loss: 0)]),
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
