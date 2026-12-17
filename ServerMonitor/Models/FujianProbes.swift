import Foundation

/// Public Komari responses omit the destination. Only use dedicated, explicitly
/// named tasks, never the first three IDs or a generic carrier summary.
struct FujianProbes {
    let tasks: [PingSeries]
    let report: TCPQualityReport?

    init(node: ServerNode, report: TCPQualityReport?) {
        let selected = FujianTarget.all.compactMap { target -> PingSeries? in
            let matches = node.pings.filter {
                $0.isAssigned && $0.name.trimmingCharacters(in: .whitespacesAndNewlines) == target.name
            }
            // Do not merge different targets which happen to have the same name.
            return matches.count == 1 ? matches.first : nil
        }
        tasks = selected
        // A scheduled report is an independent snapshot. Never splice its values
        // into a live series or backfill a failed measurement.
        if let report, !report.byProvince("福建").isEmpty,
           selected.isEmpty || selected.allSatisfy({ $0.samples.isEmpty }) {
            self.report = report
        } else {
            self.report = nil
        }
    }

    func task(for target: FujianTarget) -> PingSeries? {
        tasks.first { $0.name.trimmingCharacters(in: .whitespacesAndNewlines) == target.name }
    }
}
