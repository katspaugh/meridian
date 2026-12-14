import SwiftUI

private struct UsageWindow: Decodable {
    let label: String
    let percent: Double
    let reset: TimeInterval?

    func countdown(at now: Date) -> String? {
        guard let reset else { return nil }
        let minutes = Int(ceil((reset - now.timeIntervalSince1970) / 60))
        if minutes <= 0 { return nil }
        if minutes >= 1440 { return "\(minutes / 1440)d \((minutes % 1440) / 60)h" }
        if minutes >= 60 { return "\(minutes / 60)h \(minutes % 60)m" }
        return "\(minutes)m"
    }
}

private struct ProviderUsage: Decodable {
    let windows: [UsageWindow]
    let measured: TimeInterval?
    let hint: String?
    let status: String?
}

struct UsageBar: View {
    @State private var readings: [String: ProviderUsage] = [:]
    @State private var loading = false
    @State private var failed = false

    var body: some View {
        TimelineView(.periodic(from: .now, by: 60)) { timeline in
            HStack(spacing: 20) {
                group("Claude", id: "claude", now: timeline.date)
                group("Codex", id: "codex", now: timeline.date)
                // Shown when the bridge finds the Antigravity CLI installed.
                if readings["agy"] != nil { group("Antigravity", id: "agy", now: timeline.date) }
                Spacer(minLength: 0)
                Button {
                    Task { await refresh() }
                } label: {
                    Image(systemName: "arrow.clockwise").frame(width: 20, height: 20)
                }
                .buttonStyle(.plain)
                .disabled(loading)
                .accessibilityLabel("Refresh account usage")
                .help("Refresh account usage")
            }
            .font(.system(size: 11.5))
            .foregroundStyle(.secondary)
            .padding(.horizontal, 16)
            .frame(height: 30)
            .background(.bar)
        }
        .task {
            while !Task.isCancelled {
                await refresh()
                do { try await Task.sleep(for: .seconds(120)) } catch { break }
            }
        }
    }

    private func group(_ name: String, id: String, now: Date) -> some View {
        let reading = readings[id]
        let windows = (reading?.windows ?? []).filter { ($0.reset ?? .infinity) > now.timeIntervalSince1970 }
        var summary = windows.map { window in
            var text = "\(window.label) limit: \(Int(window.percent.rounded()))% used"
            if let left = window.countdown(at: now) { text += ", resets in " + left }
            return text
        }.joined(separator: "\n")
        if !summary.isEmpty, let measured = reading?.measured {
            let time = Date(timeIntervalSince1970: measured).formatted(date: .omitted, time: .shortened)
            summary += "\nLast reading at " + time
        }
        let hint = failed ? "Couldn’t refresh account usage." : reading?.hint ?? "Waiting for usage data."
        return HStack(spacing: 8) {
            Text(name).foregroundStyle(.primary)
            if let primary = windows.first {
                let fraction = primary.percent / 100
                ThinMeter(fraction: fraction, color: fraction >= 0.9 ? .red : Self.tint(id), width: 56)
                ForEach(windows.indices, id: \.self) { index in
                    if index != 0 { Text("·").foregroundStyle(.tertiary) }
                    Text("\(Int(windows[index].percent.rounded()))%")
                    if let left = windows[index].countdown(at: now) { Text("resets " + left).foregroundStyle(.tertiary) }
                }
            } else {
                Text(failed ? "Unavailable" : reading?.status ?? (loading ? "Loading…" : "—"))
            }
        }
        .monospacedDigit().fixedSize()
        .help(summary.isEmpty ? hint : summary)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(name + " usage. " + (summary.isEmpty ? hint : summary))
    }

    /// Claude's warm orange and Codex's neutral grey, as in the window design.
    private static func tint(_ provider: String) -> Color {
        provider == "claude" ? Color(red: 0.85, green: 0.52, blue: 0.34) : Color.secondary
    }

    @MainActor private func refresh() async {
        guard !loading else { return }
        loading = true
        defer { loading = false }
        do {
            let data = try await Bridge.run(["usage"])
            readings = try JSONDecoder().decode([String: ProviderUsage].self, from: data)
            failed = false
        } catch {
            readings = [:]
            failed = true
        }
    }
}
