# Sourced by the package build scripts, from the repository root: puts the LeafGit package
# and its two plugins into build/leafgit and build/plugins, and sets LEAFGIT_VERSION.
# shellcheck shell=bash

# patch_overleaf_cli.py edits this exact source.
OVERLEAF_COMMIT=3deb40f3b49ca4c80f41db95bd1cb216cafc6a4a
OVERLEAF_CLI=git+https://github.com/dylantmoore/overleaf-cli.git#$OVERLEAF_COMMIT
NOTEBOOKLM_VERSION=0.8.7

LEAFGIT_VERSION=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
export LEAFGIT_VERSION

rm -rf build dist
mkdir -p build/plugins/notebooklm build/plugins/overleaf build/node dist
cp -R leafgit build/leafgit
cp docs/USER_GUIDE.md build/leafgit/USER_GUIDE.md  # `lgit guide` and the Help window
find build/leafgit -name __pycache__ -type d -prune -exec rm -rf {} +

# Not in Fedora; its own dependencies are, and nfpm.yaml names them.
python3 -m pip install --quiet --no-deps --no-compile --target build/plugins/notebooklm/vendor \
    "notebooklm-py==$NOTEBOOKLM_VERSION"
rm -rf build/plugins/notebooklm/vendor/bin

npm install --global --prefix build/node --ignore-scripts --no-audit --no-fund "$OVERLEAF_CLI"
python3 packaging/patch_overleaf_cli.py build/node/lib/node_modules/overleaf-cli
chmod 0755 build/node/lib/node_modules/overleaf-cli/bin/overleaf.mjs
cp -R build/node/lib/node_modules/overleaf-cli build/plugins/overleaf/overleaf-cli
# `lgit plugin update` applies the same fixes to a newer overleaf-cli.
cp packaging/patch_overleaf_cli.py build/plugins/overleaf/patch.py

printf '{"name": "notebooklm", "version": "%s"}\n' "$NOTEBOOKLM_VERSION" \
    > build/plugins/notebooklm/plugin.json
printf '{"name": "overleaf", "version": "%s"}\n' "$OVERLEAF_COMMIT" \
    > build/plugins/overleaf/plugin.json
