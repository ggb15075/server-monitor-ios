import SwiftUI
import UIKit

@MainActor
struct TCPQualityFullReport: View {
    let report: TCPQualityReport
    let demo: Bool
    @Environment(\.dismiss) private var dismiss
    @State private var search = ""
    @State private var onlyAffected = false
    @State private var exportedImage: UIImage?
    @State private var exportError = false

    private var provinces: [String] {
        report.provinces.filter { province in
            let points = report.byProvince(province)
            let matches = search.isEmpty || province.localizedCaseInsensitiveContains(search) ||
                points.contains { $0.routeLabel.localizedCaseInsensitiveContains(search) }
            return matches && (!onlyAffected || points.contains { $0.band == .light || $0.band == .high })
        }
    }

    var body: some View {
        NavigationStack {
            List {
                Section {
                    if demo { Text("演示数据").foregroundColor(MonitorStyle.violet) }
                    Text("IPv4 大包回程 · \(TCPQualityReport.dateLabel(report.checkedAt)) 北京时间")
                    Toggle("只看有丢包的地区", isOn: $onlyAffected)
                    Text("\(provinces.count) 个地区 · 线路名称沿用 TcpQuality 标注。探测丢包率由探测包收发差计算。")
                        .foregroundColor(.secondary)
                }.font(.subheadline)
                ForEach(provinces, id: \.self) { province in
                    Section(province) {
                        TCPQualityLine(point: nil, name: "运营商", heading: true)
                        ForEach(report.byProvince(province)) { point in
                            TCPQualityLine(point: point, name: point.carrier)
                        }
                    }
                }
            }
            .navigationTitle("全部 \(report.rows.count) 个测点")
            .navigationBarTitleDisplayMode(.inline)
            .searchable(text: $search, prompt: "搜索省份或线路")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("关闭") { dismiss() } }
                ToolbarItem(placement: .primaryAction) {
                    Button {
                        exportedImage = TCPQualityExport.image(report: report, demo: demo)
                        exportError = exportedImage == nil
                    } label: { Label("导出完整长图", systemImage: "square.and.arrow.up") }
                    .accessibilityIdentifier("tcp-export")
                }
            }
            .alert("无法生成图片，请稍后重试。", isPresented: $exportError) { Button("好") {} }
            .sheet(isPresented: Binding(get: { exportedImage != nil }, set: { if !$0 { exportedImage = nil } })) {
                if let exportedImage {
                    let image = Image(uiImage: exportedImage)
                    NavigationStack {
                        ScrollView { image.resizable().scaledToFit() }
                            .navigationTitle("三网质量 · 完整长图").navigationBarTitleDisplayMode(.inline)
                            .toolbar {
                                ToolbarItem(placement: .cancellationAction) { Button("返回") { self.exportedImage = nil } }
                                ToolbarItem(placement: .primaryAction) {
                                    ShareLink(item: image, preview: SharePreview("云哨 · 三网质量", image: image)) {
                                        Text("分享")
                                    }
                                }
                            }
                    }
                }
            }
        }
    }
}

// Render all rows locally, independent of scrolling, filters and dark mode.
// No panel address, credentials, node name or IP addresses are exported.
@MainActor
struct TCPQualityExport: View {
    let report: TCPQualityReport
    let demo: Bool

    static func image(report: TCPQualityReport, demo: Bool) -> UIImage? {
        let renderer = ImageRenderer(content: TCPQualityExport(report: report, demo: demo)
            .environment(\.colorScheme, .light).environment(\.dynamicTypeSize, .medium))
        renderer.scale = 2
        return renderer.uiImage
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(demo ? "云哨 · 三网质量（演示）" : "云哨 · 三网质量")
                .font(.system(size: 28, weight: .bold))
            Text("IPv4 大包回程　\(TCPQualityReport.dateLabel(report.checkedAt)) 北京时间　\(report.rows.count) 个测点")
                .padding(.vertical, 12)
            HStack(spacing: 10) {
                ForEach(TCPLossBand.allCases, id: \.self) { band in
                    Text("\(band.rawValue)　\(report.filtered(band: band).count)")
                        .fontWeight(.semibold).foregroundColor(band.color)
                        .frame(maxWidth: .infinity).padding(.vertical, 10)
                        .background(band.color.opacity(0.09), in: RoundedRectangle(cornerRadius: 8))
                }
            }
            HStack(spacing: 12) {
                Text("地区").frame(width: 80, alignment: .leading)
                ForEach(TCPQualityReport.carriers, id: \.self) { name in
                    Text(name).frame(maxWidth: .infinity)
                }
            }
            .fontWeight(.bold).padding(.vertical, 15)
            ForEach(report.provinces, id: \.self) { province in
                Divider()
                HStack(spacing: 12) {
                    Text(province).fontWeight(.medium).frame(width: 80, alignment: .leading)
                    ForEach(TCPQualityReport.carriers, id: \.self) { carrier in
                        cell(report.rows.first { $0.province == province && $0.carrier == carrier })
                    }
                }.frame(height: 44)
            }
            Text("线路 · 平均延迟 · 探测丢包率　　来源：TcpQuality　　探测丢包率不代表业务 TCP 重传率。")
                .font(.system(size: 15)).foregroundColor(.secondary).padding(.top, 18)
        }
        .font(.system(size: 17)).monospacedDigit().foregroundColor(.black)
        .padding(34).frame(width: 1100).background(Color.white)
    }

    private func cell(_ point: TCPQualityPoint?) -> some View {
        HStack(spacing: 4) {
            Text(point?.routeLabel ?? "—").frame(maxWidth: .infinity, alignment: .leading)
            Text(point?.rttLabel ?? "—").frame(width: 98, alignment: .trailing)
            Text(point?.lossLabel ?? "—").fontWeight(.semibold).foregroundColor(point?.band.color ?? .secondary)
                .frame(width: 76, alignment: .trailing)
        }
        .lineLimit(1).minimumScaleFactor(0.72)
        .padding(6).background((point?.band.color ?? .secondary).opacity(0.065), in: RoundedRectangle(cornerRadius: 6))
    }
}
