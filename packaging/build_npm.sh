#!/usr/bin/env bash
# Build the npm package tarball (dist/winxkin-leafgit-<version>.tgz). Needs python3 + pip, node + npm, git.
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

# shellcheck source=packaging/stage.sh
source packaging/stage.sh

NPM_VERSION=$(node -p 'require("./packaging/npm/package.json").version')
if [ "$NPM_VERSION" != "$LEAFGIT_VERSION" ]; then
    echo "Version mismatch: packaging/npm/package.json is $NPM_VERSION, pyproject.toml is $LEAFGIT_VERSION" >&2
    exit 1
fi

stage=build/npm
rm -rf "$stage"
mkdir -p "$stage/bin" "$stage/lib/bin"

cp packaging/npm/package.json "$stage/package.json"
cp packaging/npm/bin/lgit.js "$stage/bin/lgit.js"
cp packaging/npm/lib/launcher.js "$stage/lib/launcher.js"
chmod 0755 "$stage/bin/lgit.js"
cp README.md "$stage/"

cp -R build/leafgit "$stage/lib/leafgit"
cp -R build/plugins "$stage/lib/plugins"
cp -R global-skills "$stage/lib/global-skills"
cp packaging/lgit.py "$stage/lib/lgit.py"
cp packaging/overleaf.py "$stage/lib/bin/overleaf"
cp packaging/notebooklm.py "$stage/lib/bin/notebooklm"
cp packaging/python-requirements.txt "$stage/lib/requirements.txt"
chmod 0755 "$stage/lib/lgit.py" "$stage/lib/bin/overleaf" "$stage/lib/bin/notebooklm"
echo npm > "$stage/lib/install-kind"

(cd "$stage" && npm pack --pack-destination ../../dist)
ls -l dist
