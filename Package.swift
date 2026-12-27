// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "Meridian",
    platforms: [.macOS(.v26)],
    dependencies: [
        .package(url: "https://github.com/gonzalezreal/swift-markdown-ui", exact: "2.4.1"),
        .package(url: "https://github.com/Lakr233/libghostty-spm", revision: "bef6a409a2de17f5e0e81027c15f4bb488dc2cec")
    ],
    targets: [
        .executableTarget(name: "Meridian", dependencies: [
            .product(name: "MarkdownUI", package: "swift-markdown-ui"),
            .product(name: "GhosttyTerminal", package: "libghostty-spm")
        ], path: "Sources", exclude: ["meridian_paths.py", "core_client.py", "effects.py", "generated_states.py", "activity_schema.py", "event_log.py", "claude_queue.py", "activity_writes.py", "beads_maintenance.py", "streams.py", "workstream_log.py", "beads.py", "workstream_links.py", "lead.py", "linear_workstreams.py", "subagents.py", "substreams.py", "handoff.py", "checkpoints.py", "worktree_setup.py", "agent_navigation.py", "codex_session.py", "agy_session.py", "opencode_session.py", "opencode-plugin", "usage_limits.py", "peer_message.py",
                       "pipeline.py", "pipeline_tracker.py", "code_graph.py", "workstream_review.py", "workflow_data.py", "workflow_scores.py", "retro.py", "scoped_rules.py",
                       "app_settings.py", "bot_profiles.py", "soul_bots.py", "manager_reviews.py", "manager_comments.py", "manager.py", "manager_store.py", "manager_brain.py", "watch.py", "manager_role.md"], resources: [.process("AgentIcons.xcassets")]),
        .testTarget(name: "MeridianTests", dependencies: ["Meridian"], path: "Tests/MeridianTests")
    ],
    swiftLanguageModes: [.v5]
)
