import SwiftUI
import UIKit

@MainActor
struct SpeedShareView: View {
    let report: SpeedReport
    var demo = false
    @Environment(\.dismiss) private var dismiss
    @State private var exportedImage: UIImage?
    @State private var failed = false

    var body: some View {
        NavigationStack {
            ScrollView {
                if let exportedImage {
                    Image(uiImage: exportedImage).resizable().scaledToFit()
                        .accessibilityLabel("包含全部测点的单线程测速长图")
                        .accessibilityIdentifier("speedtest-poster")
                } else if failed {
                    Text("无法生成长图。").foregroundColor(.secondary).padding()
                } else {
                    ProgressView().padding()
                }
            }
            .background(Color(red: 0.065, green: 0.087, blue: 0.14))
            .navigationTitle("单线程测速 · 完整长图")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("关闭") { dismiss() } }
                ToolbarItem(placement: .primaryAction) {
                    if let exportedImage {
                        let image = Image(uiImage: exportedImage)
                        ShareLink(item: image, preview: SharePreview("云哨 · 单线程测速", image: image)) {
                            Label("分享长图", systemImage: "square.and.arrow.up")
                        }.accessibilityIdentifier("speedtest-export")
                    }
                }
            }
            .task {
                guard exportedImage == nil && !failed else { return }
                let renderer = ImageRenderer(content: poster.environment(\.dynamicTypeSize, .medium))
                renderer.scale = 2
                exportedImage = renderer.uiImage
                failed = exportedImage == nil
            }
        }
    }

    private var poster: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(demo ? "云哨 · 单线程测速（演示）" : "云哨 · 单线程测速")
                .font(.system(size: 30, weight: .bold))
            detail("\(TCPQualityReport.dateLabel(report.checkedAt)) 北京时间 · 国内双向有效样本 \(report.sampleCount)/\(report.domestic.count)")
            detail("\(report.options.cityLabel) · 每点每向 \(report.options.sizeMib) MiB · 目标载荷约 \(report.options.budgetLabel)")
            detail("国内中位数：回程 \(value(report.medianReturn))，去程 \(value(report.medianForward))；最高回程重传 \(retrans(report.maxRetrans))")
            ForEach(SpeedOptions.domesticCities, id: \.self) { city in
                let rows = report.domestic.filter { $0.city == city }
                if !rows.isEmpty {
                    Text(city).font(.system(size: 20, weight: .semibold)).padding(.top, 4)
                    ForEach(rows) { row in posterRow(row, international: false) }
                }
            }
            if let row = report.international {
                Text("国际 · Apple IPv4").font(.system(size: 20, weight: .semibold)).padding(.top, 4)
                posterRow(row, international: true)
            }
            Text("TCP 参数").font(.system(size: 20, weight: .semibold)).padding(.top, 4)
            ForEach(Array(report.tcp.entries.enumerated()), id: \.offset) { _, field in
                detail("\(field.0)：\(field.1)")
            }
            detail("回程：VPS → 国内测点；去程：国内测点 → VPS。耗时为对应连接 TLS 握手，不是单向传播延迟。— 表示未取得有效数据。")
        }
        .foregroundColor(.white)
        .padding(26)
        .frame(width: 610, alignment: .leading)
        .background(Color(red: 0.065, green: 0.087, blue: 0.14))
    }

    private func posterRow(_ row: SpeedRow, international: Bool) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(alignment: .top, spacing: 8) {
                Text(row.carrier).fontWeight(.semibold).frame(width: 80, alignment: .leading)
                VStack(alignment: .leading, spacing: 3) {
                    Text((international ? "下载 " : "回程 ") + value(row.returnMbps))
                    detail(SpeedRow.metric(row.returnMs, decimals: 0, unit: " ms"))
                }.frame(maxWidth: .infinity, alignment: .leading)
                VStack(alignment: .leading, spacing: 3) {
                    Text((international ? "上传 " : "去程 ") + value(row.forwardMbps))
                    detail(SpeedRow.metric(row.forwardMs, decimals: 0, unit: " ms"))
                }.frame(maxWidth: .infinity, alignment: .leading)
                Text("重传 " + retrans(row.retransPct)).frame(width: 90, alignment: .leading)
            }.font(.system(size: 15)).monospacedDigit()
            if let reason = row.missingReason { detail(reason) }
            HStack(spacing: 5) {
                Capsule().fill(Color.cyan).frame(width: barWidth(row.returnMbps), height: 3)
                Capsule().fill(Color.green).frame(width: barWidth(row.forwardMbps), height: 3)
            }
        }.padding(10).background(Color.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 6))
    }

    private func barWidth(_ metric: Double?) -> CGFloat {
        let largest = report.rows.flatMap { [$0.returnMbps, $0.forwardMbps].compactMap { $0 } }.max() ?? 0
        guard largest > 0, let metric, metric.isFinite else { return 0 }
        return CGFloat(max(0, min(metric / largest, 1)) * 200)
    }

    private func detail(_ text: String) -> some View {
        Text(text).font(.system(size: 13)).foregroundColor(.white.opacity(0.76))
            .fixedSize(horizontal: false, vertical: true)
    }

    private func value(_ metric: Double?) -> String { SpeedRow.metric(metric, decimals: 1, unit: " Mbps") }
    private func retrans(_ metric: Double?) -> String { SpeedRow.metric(metric, decimals: 2, unit: "%") }
}
