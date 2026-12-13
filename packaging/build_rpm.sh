#!/usr/bin/env bash
# Build the noarch RPM into dist/. Needs python3 + pip, node + npm, git and nfpm.
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

# shellcheck source=packaging/stage.sh
source packaging/stage.sh

"${NFPM:-nfpm}" package --config nfpm.yaml --packager rpm --target dist
ls -l dist
