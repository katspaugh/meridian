#!/bin/sh
# Renders Antigravity's press-kit mark into the asset catalog's 1x and 2x PNGs.
# The SVG relies on masks and blur filters, so a browser draws it: headless Google Chrome.
# Usage: scripts/render_antigravity_icon.sh [path to Chrome]
set -eu
cd "$(dirname "$0")/.."
chrome=${1:-"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"}
source=Assets/AgentIcons/antigravity-icon__full-color.svg
target=Sources/AgentIcons.xcassets/Antigravity.imageset
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
# Frame the mark: drawn, it spans about x 22-156 and y 28-152 of the 180-unit view box.
sed 's/viewBox="0 0 180 180"/viewBox="20 20 140 140"/' "$source" > "$work/framed.svg"
for size in 16 32; do
    printf '<!doctype html><html><body style="margin:0;background:transparent"><img src="framed.svg" width="%s" height="%s" style="display:block"></body></html>\n' "$size" "$size" > "$work/page$size.html"
    "$chrome" --headless=new --disable-gpu --hide-scrollbars --default-background-color=00000000 \
        --force-device-scale-factor=1 --user-data-dir="$work/profile" --window-size="$size,$size" \
        --screenshot="$work/icon$size.png" "file://$work/page$size.html" >/dev/null 2>&1
done
cp "$work/icon16.png" "$target/Antigravity.png"
cp "$work/icon32.png" "$target/Antigravity@2x.png"
