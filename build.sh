#!/bin/sh
set -eu
cd "$(dirname "$0")"
# ARCH is arm64 or x86_64. OUT is the folder that receives Meridian.app.
# VERSION becomes CFBundleShortVersionString.
ARCH=${ARCH:-$(uname -m)}
OUT=${OUT:-build}
VERSION=${VERSION:-0.1}
app=$OUT/Meridian.app
contents=$app/Contents
mkdir -p "$contents/MacOS" "$contents/Resources" "$contents/Helpers" "$contents/Resources/ThirdParty"
helpers=$(mktemp -d)
trap 'rm -rf "$helpers"' EXIT
scripts/helpers.sh "$ARCH" "$helpers"
swift build -c release --arch "$ARCH"
bin=$(swift build -c release --arch "$ARCH" --show-bin-path)
cp "$bin/Meridian" "$contents/MacOS/"
cp "$helpers/bd" "$helpers/dtach" "$helpers/meridian-host" "$helpers/meridian" "$helpers/meridian-ts" "$helpers/meridian-graph" "$contents/Helpers/"
cp "$helpers/beads-LICENSE" "$helpers/dtach-COPYING" "$helpers/meridian-host-LICENSES" "$helpers/treesitter-LICENSE" Assets/ThirdParty/NOTICE "$contents/Resources/ThirdParty/"
for bundle in "$bin"/GhosttyKit_GhosttyTerminal.bundle "$bin"/Meridian_Meridian.bundle; do
    cp -R "$bundle" "$contents/Resources/"
done
# streams.py last, and new modules before their importers: a hook that fires during a rebuild must find every import.
cp Sources/meridian_paths.py Sources/core_client.py Sources/effects.py Sources/generated_states.py Sources/workstream_links.py Sources/lead.py Sources/activity_schema.py Sources/event_log.py Sources/claude_queue.py Sources/activity_writes.py Sources/beads_maintenance.py Sources/workstream_log.py Sources/beads.py Sources/scoped_rules.py Sources/linear_workstreams.py Sources/subagents.py Sources/substreams.py Sources/handoff.py Sources/checkpoints.py Sources/worktree_setup.py Sources/agent_navigation.py Sources/codex_session.py Sources/agy_session.py Sources/opencode_session.py Sources/usage_limits.py Sources/peer_message.py \
    Sources/pipeline.py Sources/pipeline_tracker.py Sources/code_graph.py Sources/workstream_review.py Sources/workflow_data.py Sources/workflow_scores.py Sources/retro.py \
    Sources/app_settings.py Sources/bot_profiles.py Sources/soul_bots.py Sources/manager_comments.py Sources/manager_reviews.py Sources/manager.py Sources/manager_store.py Sources/manager_brain.py Sources/watch.py Sources/manager_role.md "$contents/Resources/"
mkdir -p "$contents/Resources/opencode-plugin"
cp Sources/opencode-plugin/generated_states.js Sources/opencode-plugin/index.js "$contents/Resources/opencode-plugin/"
cp Sources/streams.py "$contents/Resources/"
plugin="$contents/Resources/agent-view"
mkdir -p "$plugin/.claude-plugin" "$plugin/hooks"
cp Assets/agent-view/.claude-plugin/plugin.json "$plugin/.claude-plugin/"
cp Assets/agent-view/hooks/hooks.json Assets/agent-view/hooks/register.js "$plugin/hooks/"
cp Assets/Meridian.icns "$contents/Resources/"
cat > "$contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.meridian.app</string>
<key>CFBundleName</key><string>Meridian</string>
<key>CFBundleDisplayName</key><string>Meridian</string>
<key>CFBundleIconFile</key><string>Meridian.icns</string>
<key>CFBundleExecutable</key><string>Meridian</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>$VERSION</string>
<key>CFBundleVersion</key><string>1</string>
<key>LSMinimumSystemVersion</key><string>26.0</string>
</dict></plist>
PLIST
# Ad-hoc signatures change on every build, so macOS forgets folder permissions each time.
# Set MERIDIAN_SIGN_IDENTITY (for example "Apple Development") to keep them across rebuilds.
# Sign from the inside out: the helpers first, then the app that seals them.
codesign --force --sign "${MERIDIAN_SIGN_IDENTITY:--}" "$contents/Helpers/bd" "$contents/Helpers/dtach" "$contents/Helpers/meridian-host" "$contents/Helpers/meridian" "$contents/Helpers/meridian-ts" "$contents/Helpers/meridian-graph"
codesign --force --sign "${MERIDIAN_SIGN_IDENTITY:--}" "$app"
