#!/bin/sh
set -eu
cd "$(dirname "$0")"
contents=build/Meridian.app/Contents
mkdir -p "$contents/MacOS" "$contents/Resources"
swift build -c release
bin=$(swift build -c release --show-bin-path)
cp "$bin/Meridian" "$contents/MacOS/"
for bundle in "$bin"/GhosttyKit_GhosttyTerminal.bundle "$bin"/Meridian_Meridian.bundle; do
    cp -R "$bundle" "$contents/Resources/"
done
# streams.py last: a hook that fires during a rebuild must find every module it imports.
cp Sources/meridian_paths.py Sources/workstream_log.py Sources/workstream_links.py Sources/linear_workstreams.py Sources/subagents.py Sources/substreams.py Sources/agent_navigation.py Sources/codex_session.py Sources/usage_limits.py \
    Sources/pipeline.py Sources/pipeline_tracker.py Sources/workstream_review.py Sources/workflow_data.py Sources/workflow_scores.py Sources/retro.py \
    Sources/app_settings.py Sources/bot_profiles.py Sources/soul_bots.py Sources/manager_comments.py Sources/manager_reviews.py Sources/manager.py Sources/manager_store.py Sources/manager_brain.py Sources/manager_role.md "$contents/Resources/"
cp Sources/streams.py "$contents/Resources/"
plugin="$contents/Resources/agent-view"
mkdir -p "$plugin/.claude-plugin" "$plugin/hooks"
cp Assets/agent-view/.claude-plugin/plugin.json "$plugin/.claude-plugin/"
cp Assets/agent-view/hooks/hooks.json Assets/agent-view/hooks/register.js "$plugin/hooks/"
cp Assets/Meridian.icns "$contents/Resources/"
cat > "$contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.meridian.app</string>
<key>CFBundleName</key><string>Meridian</string>
<key>CFBundleDisplayName</key><string>Meridian</string>
<key>CFBundleIconFile</key><string>Meridian.icns</string>
<key>CFBundleExecutable</key><string>Meridian</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>0.1</string>
<key>CFBundleVersion</key><string>1</string>
</dict></plist>
PLIST
# Ad-hoc signatures change on every build, so macOS forgets folder permissions each time.
# Set MERIDIAN_SIGN_IDENTITY (for example "Apple Development") to keep them across rebuilds.
codesign --force --sign "${MERIDIAN_SIGN_IDENTITY:--}" build/Meridian.app
