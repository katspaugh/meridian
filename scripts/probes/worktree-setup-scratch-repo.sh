#!/bin/sh
# Builds a disposable checkout for one worktree setup case in a new temporary folder under TMPDIR.
# Usage: worktree-setup-scratch-repo.sh MODE
# Prints two words: the folder to create the workstream from, and an expectations file for
# worktree-setup-proof.sh (EXPECT=...). Every case has node_modules and .env files at the root and in apps/web,
# and ignores `node_modules/` with a trailing slash, a pattern that does not match a symlink.
#   unreachable  origin's URL points at a missing path after one fetch; the checkout has a local-only commit,
#                and the workstream is created from the apps/web subfolder. Expect the last fetched origin/main
#                and a note.
#   reachable    origin is a reachable local repository whose default branch changed from main to develop
#                after the checkout remembered origin/HEAD as main. develop force-tracks a file in the ignored
#                config/ folder, which holds a .env in the checkout. The checkout also has apps/[id]/node_modules
#                (glob characters), a virtualenv folder named apps/api/.env and a regular file named
#                apps/api/node_modules. Expect develop's tip, no note, and neither apps/api path linked.
#   no-default   like unreachable, but the checkout also forgot every origin ref. Expect HEAD and a note.
#   no-origin    no origin remote. Expect HEAD and no note.
set -eu
mode=$1
dir=$(mktemp -d "${TMPDIR:-/tmp}/worktree-setup.XXXXXX")
c() { git -c user.name=p -c user.email=p@e "$@"; }
git init -q --bare -b main "$dir/origin.git"
git init -q -b main "$dir/checkout"
cd "$dir/checkout"
printf 'node_modules/\n.env\n.env.*\nconfig/\n' > .gitignore
mkdir -p apps/web 'apps/[id]' apps/api
echo '{}' > apps/web/package.json
echo 'export default 1' > 'apps/[id]/page.js'
echo '{}' > apps/api/package.json
git add . && c commit -qm init
git remote add origin "$dir/origin.git"
git push -q -u origin main
git remote set-head origin main
echo local > local.txt
git add local.txt && c commit -qm "local only"
mkdir -p node_modules/pkg apps/web/node_modules/pkg
echo 'module.exports = 1' > apps/web/node_modules/pkg/index.js
echo SECRET=1 > .env
echo WEB=1 > apps/web/.env.local
folder=$dir/checkout
links=".env apps/web/.env.local apps/web/node_modules node_modules"
case $mode in
unreachable)
    folder=$dir/checkout/apps/web
    base=$(git rev-parse refs/remotes/origin/main)
    note="Could not fetch main from origin, so this worktree starts from the last fetched origin/main"
    git remote set-url origin "$dir/missing.git" ;;
reachable)
    git clone -q "$dir/origin.git" "$dir/other"
    git -C "$dir/other" checkout -qb develop
    mkdir -p "$dir/other/config"
    echo '{}' > "$dir/other/config/settings.json"
    git -C "$dir/other" add -f config/settings.json
    c -C "$dir/other" commit -qm "develop: track config/settings.json"
    git -C "$dir/other" push -q origin develop
    git -C "$dir/origin.git" symbolic-ref HEAD refs/heads/develop
    base=$(git -C "$dir/other" rev-parse HEAD)
    note=""
    mkdir -p 'apps/[id]/node_modules' config apps/api/.env/bin
    echo CONFIG=1 > config/.env
    echo 'not a folder' > apps/api/node_modules
    printf 'apps/api/node_modules\n' >> .git/info/exclude
    links=".env apps/[id]/node_modules apps/web/.env.local apps/web/node_modules config/.env node_modules" ;;
no-default)
    base=$(git rev-parse HEAD)
    note="Could not find origin's default branch, so this worktree starts from the checkout's current commit."
    git remote set-url origin "$dir/missing.git"
    git remote set-head origin -d
    git update-ref -d refs/remotes/origin/main ;;
no-origin)
    base=$(git rev-parse HEAD)
    note=""
    git remote remove origin ;;
*)
    echo "unknown mode: $mode" >&2
    exit 2 ;;
esac
printf 'expect_base=%s\nexpect_note="%s"\nexpect_links="%s"\n' "$base" "$note" "$links" > "$dir/expect"
echo "$folder $dir/expect"
