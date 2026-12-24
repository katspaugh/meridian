import SwiftUI

struct WorkstreamReview: Decodable, Identifiable {
    struct Reviewer: Decodable, Identifiable {
        let terminal, name, model: String
        let status: ReviewStatus
        let detail: String
        var id: String { terminal }
    }

    let id: Int
    let revision, rules: String
    let status: ReviewStatus
    let request, evidence, diff: String
    let images: [String]
    let localEvidence: [String]?
    let reviewers: [Reviewer]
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
                        Text(stream.reviewHistory[0].status.word).font(.caption).foregroundStyle(.secondary)
                    }
                }.buttonStyle(.plain)
            }
        }
    }
}
