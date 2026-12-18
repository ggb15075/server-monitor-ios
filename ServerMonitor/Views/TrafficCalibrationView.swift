import SwiftUI

struct TrafficCalibration {
    let used: Int64
    let limit: Int64
    let base: Int
    let direction: String
    let reset: Date
    let zone: String
    let monthly: Bool

    static func bytes(_ text: String, base: Int) -> Int64? {
        let input = text.trimmingCharacters(in: .whitespacesAndNewlines).replacingOccurrences(of: ",", with: ".")
        guard base == 1000 || base == 1024,
              input.range(of: #"^[0-9]{1,9}(\.[0-9]{1,9})?$"#, options: .regularExpression) != nil,
              let number = Decimal(string: input, locale: Locale(identifier: "en_US_POSIX")) else { return nil }
        return NSDecimalNumber(decimal: number * Decimal(base * base * base)).int64Value
    }

    func parameters(nodeID: String) -> [String: Any] {
        ["uuid": nodeID, "used_bytes": used, "limit_bytes": limit, "direction": direction,
         "unit_base": base, "next_reset": Int(reset.timeIntervalSince1970), "timezone": zone, "monthly": monthly]
    }
}

struct TrafficCalibrationForm {
    var amount = ""
    var quota: String
    var base: Int
    var direction: String
    var reset: Date?
    var zone: String
    var monthly: Bool
    let zones: [String]
    let openedAt: Date

    init(node: ServerNode, report: TrafficReport, now: Date = Date()) {
        let unit = report.unitBase == 1000 ? 1000 : 1024
        base = unit
        let bytes = report.limitBytes ?? node.trafficLimitBytes
        quota = bytes.map { String(format: "%.9g", $0 / Double(unit * unit * unit)) } ?? ""
        let directions = ["up", "down", "max", "sum"]
        if let saved = report.direction, directions.contains(saved) {
            direction = saved
        } else {
            direction = directions.contains(node.trafficLimitType) ? node.trafficLimitType : "sum"
        }
        let savedZone = report.timezone ?? ""
        let selected = !savedZone.isEmpty && TimeZone(identifier: savedZone) != nil
            ? savedZone : TimeZone.current.identifier
        zone = selected
        zones = Array(Set([selected, TimeZone.current.identifier, "Asia/Shanghai", "UTC",
                           "America/Toronto", "America/New_York", "America/Los_Angeles", "Etc/GMT+5"])).sorted()
        monthly = report.monthly ?? false
        openedAt = now
        // A picker needs a display date, but a new plan has no billable reset until one is selected.
        if let stamp = report.nextReset, stamp > Int(now.timeIntervalSince1970),
           stamp <= Int(now.timeIntervalSince1970) + 370 * 86400 {
            reset = Date(timeIntervalSince1970: Double(stamp))
        }
    }

    func calibration(at now: Date) -> TrafficCalibration? {
        guard let reset, reset > now, reset.timeIntervalSince(now) <= 370 * 86400,
              let used = TrafficCalibration.bytes(amount, base: base),
              let limit = TrafficCalibration.bytes(quota, base: base), limit > 0 else { return nil }
        return TrafficCalibration(used: used, limit: limit, base: base, direction: direction,
                                  reset: reset, zone: zone, monthly: monthly)
    }
}

@MainActor
struct TrafficCalibrationView: View {
    @EnvironmentObject private var store: MonitorStore
    @Environment(\.dismiss) private var dismiss
    let node: ServerNode
    let connection: String
    @State private var form: TrafficCalibrationForm
    @State private var saving = false
    @State private var error: String?

    init(node: ServerNode, report: TrafficReport, connection: String) {
        self.node = node
        self.connection = connection
        _form = State(initialValue: TrafficCalibrationForm(node: node, report: report))
    }

    private var reading: Int? { store.trafficReports[node.id]?.sampleAt }
    private var calibration: TrafficCalibration? {
        let now = Date()
        guard let at = reading, (-120...900).contains(Int(now.timeIntervalSince1970) - at),
              connection == store.connectionID else { return nil }
        return form.calibration(at: now)
    }

    private var resetSelection: Binding<Date> {
        Binding(get: { form.reset ?? form.openedAt }, set: { value in
            form.reset = Date(timeIntervalSince1970: floor(value.timeIntervalSince1970 / 60) * 60)
        })
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Text(node.name).font(.headline)
                    if let at = reading {
                        Text("vnStat 采样于 \(Date(timeIntervalSince1970: Double(at)).formatted())")
                    } else {
                        Text("等待这台服务器首次上报 vnStat 数据。").foregroundColor(.orange)
                    }
                } footer: {
                    Text("请用商家后台当前账期的最新用量。仅最近 15 分钟内的采样可用于校准。")
                }
                Section("商家账单") {
                    Picker("单位", selection: $form.base) {
                        Text("GB（1000）").tag(1000)
                        Text("GiB（1024）").tag(1024)
                    }
                    HStack { Text("本期已用"); TextField("输入当前读数", text: $form.amount).keyboardType(.decimalPad) }
                    HStack { Text("套餐额度"); TextField("输入总量", text: $form.quota).keyboardType(.decimalPad) }
                    Picker("计费方向", selection: $form.direction) {
                        Text("上传与下载相加").tag("sum")
                        Text("仅上传").tag("up")
                        Text("仅下载").tag("down")
                        Text("两个方向的增量取大").tag("max")
                    }
                }
                Section {
                    Picker("结算时区", selection: $form.zone) {
                        ForEach(form.zones, id: \.self) { value in
                            Text(value == "Etc/GMT+5" ? "EST（固定 UTC−5）" : value).tag(value)
                        }
                    }
                    DatePicker("下次重置", selection: resetSelection)
                        .environment(\.timeZone, TimeZone(identifier: form.zone) ?? .current)
                    if let reset = form.reset {
                        if reset <= Date() || reset.timeIntervalSinceNow > 370 * 86400 {
                            Text("请选择未来 370 天内的重置时间。").foregroundColor(.orange)
                        }
                    } else {
                        Text("请按商家后台选择下次重置日期和时间。").foregroundColor(.orange)
                    }
                    Toggle("此后每月同日重置", isOn: $form.monthly)
                } footer: {
                    Text("请核对商家实际时区、重置时刻和计费方向。保存后以当前读数为起点，按网卡增量估算。")
                }
                if let error { Text(error).foregroundColor(.red) }
            }
            .navigationTitle("校准账期流量")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }.disabled(saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("保存") {
                        guard let value = calibration else { return }
                        saving = true
                        Task {
                            defer { saving = false }
                            do {
                                try await store.calibrate(nodeID: node.id, calibration: value, connection: connection)
                                dismiss()
                            } catch {
                                self.error = "校准未确认。请刷新后核对采样、账期和管理员权限。"
                            }
                        }
                    }.disabled(saving || calibration == nil)
                }
            }
            .interactiveDismissDisabled(saving)
            .task { _ = try? await store.fetchRouteStatus(nodeID: node.id) }
        }
    }
}
