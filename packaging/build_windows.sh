#!/usr/bin/env bash
# Build the Windows installer (unsigned) into dist/ from the .deb files already there.
# Needs makensis (apt install nsis); it runs on Linux.
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

version=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
"${MAKENSIS:-makensis}" -V2 "-DVERSION=$version" "-DDEBDIR=$PWD/dist" \
    "-DOUTFILE=$PWD/dist/leafgit-$version-windows-setup.exe" packaging/windows/leafgit.nsi
ls -l dist
