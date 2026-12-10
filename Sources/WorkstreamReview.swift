import SwiftUI

struct WorkstreamReview: Decodable, Identifiable {
    struct Reviewer: Decodable, Identifiable {
        let terminal, name, model, status, detail: String
        var id: String { terminal }
    }

    let id: Int
    let revision, rules, status, request, evidence, diff: String
    let images: [String]
    let localEvidence: [String]?
    let reviewers: [Reviewer]
}

struct WorkstreamReviewSection: View {
    let reviews: [WorkstreamReview]
    let streamID: String
    @Environment(\.openWindow) private var openWindow
    @State private var currentRevision: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            SectionLabel("Review")
            if let latest = reviews.first {
                details(latest)
                if let currentRevision, currentRevision != latest.revision {
                    Label("Files have changed since this review", systemImage: "clock.arrow.circlepath")
                        .foregroundStyle(.orange)
                }
                ForEach(reviews.dropFirst()) { review in
                    DisclosureGroup("Earlier review · " + String(review.revision.prefix(9))) {
                        details(review)
                    }
                }
            }
        }
        .font(.callout)
        .task(id: reviews.first?.id) {
            currentRevision = nil
            while !Task.isCancelled {
                if let data = try? await Bridge.run(["review-current", streamID]),
                   let value = try? JSONDecoder().decode(String.self, from: data), !Task.isCancelled {
                    currentRevision = value
                }
                try? await Task.sleep(for: .seconds(30))
            }
        }
    }

    private func details(_ review: WorkstreamReview) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(review.status).fontWeight(.semibold)
                Spacer()
                Button(String(review.revision.prefix(9))) {
                    openWindow(id: "document", value: URL(fileURLWithPath: review.diff))
                }
                .font(.caption.monospaced()).help("Open reviewed change")
            }
            DisclosureGroup("Request and review instructions") {
                Text(review.request + "\n\n" + review.rules).textSelection(.enabled)
            }
            DisclosureGroup("Verification evidence") {
                Text(review.evidence).textSelection(.enabled)
            }
            ForEach(review.images, id: \.self) { path in
                Button(URL(fileURLWithPath: path).lastPathComponent) {
                    NSWorkspace.shared.open(URL(fileURLWithPath: path))
                }
            }
            if let local = review.localEvidence, !local.isEmpty {
                Text("For owner review").font(.caption.bold())
                ForEach(local, id: \.self) { path in
                    Button(URL(fileURLWithPath: path).lastPathComponent) {
                        NSWorkspace.shared.open(URL(fileURLWithPath: path))
                    }
                }
            }
            ForEach(review.reviewers) { reviewer in
                DisclosureGroup {
                    Text(reviewer.model + " · high effort").font(.caption).foregroundStyle(.secondary)
                    if !reviewer.detail.isEmpty { Text(reviewer.detail).textSelection(.enabled) }
                } label: {
                    Text(reviewer.name + " · " + reviewer.status)
                }
            }
        }
    }
}

struct ReviewerOverview: View {
    let streams: [Stream]
    let open: (Stream) -> Void

    var body: some View {
        let reviewed = streams.filter { !$0.reviewHistory.isEmpty }
        if reviewed.isEmpty {
            ContentUnavailableView("No reviews yet", systemImage: "checklist",
                                   description: Text("Implementation handoffs appear here automatically."))
        } else {
            List(reviewed) { stream in
                Button { open(stream) } label: {
                    VStack(alignment: .leading) {
                        Text(stream.title)
                        Text(stream.reviewHistory[0].status).font(.caption).foregroundStyle(.secondary)
                    }
                }.buttonStyle(.plain)
            }
        }
    }
}
