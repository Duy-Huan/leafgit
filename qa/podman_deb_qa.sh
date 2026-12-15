#!/usr/bin/env bash
# Real-package Debian/Ubuntu (.deb) Install, Run & Uninstall QA in an isolated Podman container.
# Usage: bash qa/podman_deb_qa.sh [path/to/leafgit_*_amd64.deb]
set -euo pipefail

DEB_PATH="${1:-}"
TMP_DIR="$(mktemp -d -t lgit-deb-qa-XXXXXX)"
CID="leafgit-deb-qa-$$"

cleanup() {
  echo "=== Teardown Ubuntu .deb QA container ==="
  podman rm -f "$CID" >/dev/null 2>&1 || true
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

if [[ -z "$DEB_PATH" ]]; then
  echo "=== Downloading latest LeafGit .deb from GitHub Releases ==="
  gh release download --repo Duy-Huan/leafgit --pattern '*_amd64.deb' --dir "$TMP_DIR"
  DEB_PATH="$(find "$TMP_DIR" -maxdepth 1 -name '*_amd64.deb' | head -n 1)"
fi
[[ -f "$DEB_PATH" ]] || { echo "ERROR: .deb not found: $DEB_PATH" >&2; exit 1; }
echo "Using DEB: $DEB_PATH"

podman run -d --name "$CID" docker.io/library/ubuntu:24.04 sleep 600 >/dev/null
podman cp "$DEB_PATH" "$CID:/tmp/leafgit.deb"

podman exec "$CID" bash -euo pipefail -c '
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends git /tmp/leafgit.deb
VER="$(lgit --version)"
echo "DEB_INSTALLED: $VER"
[[ "$VER" == LeafGit* ]]

export LEAFGIT_CONFIG_DIR=/tmp/lgit-cfg
export GIT_AUTHOR_NAME="LeafGit QA"
export GIT_AUTHOR_EMAIL="qa@leafgit.local"
export GIT_COMMITTER_NAME="LeafGit QA"
export GIT_COMMITTER_EMAIL="qa@leafgit.local"
mkdir -p /tmp/papers
lgit new deb-paper --template article --parent /tmp/papers --no-memory
cd /tmp/papers/deb-paper
lgit submit lock "Ubuntu QA" --note "R1" | grep -q "submit-r1-ubuntu-qa-v1.0"
echo "DEB_WORKFLOW_OK"

apt-get remove -y -qq leafgit
[[ ! -x /usr/bin/lgit ]]
[[ -f /tmp/papers/deb-paper/main.tex ]]
echo "DEB_UNINSTALL_CLEAN_OK"
'
echo "=== PODMAN UBUNTU .DEB QA: ALL PASSED ==="
