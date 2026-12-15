#!/usr/bin/env bash
# Real-package Fedora RPM Install -> Use -> Clean Uninstall (F13/X01) -> Reinstall QA in Podman.
# Usage: bash qa/podman_lifecycle_qa.sh [path/to/leafgit-*.noarch.rpm]
set -euo pipefail

RPM_PATH="${1:-}"
TMP_DIR="$(mktemp -d -t lgit-rpm-life-XXXXXX)"
CID="leafgit-rpm-life-$$"

cleanup() {
  echo "=== Teardown Fedora RPM lifecycle QA container ==="
  podman rm -f "$CID" >/dev/null 2>&1 || true
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

if [[ -z "$RPM_PATH" ]]; then
  echo "=== Downloading latest LeafGit RPM from GitHub Releases ==="
  gh release download --repo Duy-Huan/leafgit --pattern '*.noarch.rpm' --dir "$TMP_DIR"
  RPM_PATH="$(find "$TMP_DIR" -maxdepth 1 -name '*.noarch.rpm' | head -n 1)"
fi
[[ -f "$RPM_PATH" ]] || { echo "ERROR: RPM not found: $RPM_PATH" >&2; exit 1; }
echo "Using RPM: $RPM_PATH"

BASE_IMG="$(podman images --format '{{.Repository}}:{{.Tag}}' | grep '^localhost/leafgit-qa-base:' | head -n 1 || true)"
BASE_IMG="${BASE_IMG:-registry.fedoraproject.org/fedora-toolbox:45}"
echo "Using base image: $BASE_IMG"
podman run -d --name "$CID" "$BASE_IMG" sleep 3600 >/dev/null
podman cp "$RPM_PATH" "$CID:/tmp/leafgit.rpm"

podman exec "$CID" bash -euo pipefail -c '
dnf install -y -q --setopt=install_weak_deps=False /tmp/leafgit.rpm
VER1="$(lgit --version)"
echo "RPM_INSTALL_1: $VER1"

export LEAFGIT_CONFIG_DIR=/tmp/lgit-cfg
export GIT_AUTHOR_NAME="LeafGit QA"
export GIT_AUTHOR_EMAIL="qa@leafgit.local"
export GIT_COMMITTER_NAME="LeafGit QA"
export GIT_COMMITTER_EMAIL="qa@leafgit.local"
mkdir -p /tmp/papers
lgit new life-paper --template article --parent /tmp/papers --no-memory
cd /tmp/papers/life-paper
lgit submit lock "Lifecycle QA" | grep -q "submit-r1-lifecycle-qa-v1.0"

# F13 / X01: dnf remove must leave zero package/bytecode files while keeping user papers & config
dnf remove -y -q --noautoremove leafgit
[[ ! -e /usr/bin/lgit ]]
[[ ! -d /usr/lib/leafgit ]]
[[ -f /tmp/papers/life-paper/main.tex ]]
[[ -d /tmp/lgit-cfg ]]
echo "RPM_UNINSTALL_CLEAN_OK"

# Reinstall cleanly and verify existing paper & config still work
dnf install -y -q --setopt=install_weak_deps=False /tmp/leafgit.rpm
VER2="$(lgit --version)"
echo "RPM_REINSTALL_2: $VER2"
[[ "$VER1" == "$VER2" ]]
lgit submit status | grep -q "submit-r1-lifecycle-qa-v1.0"
echo "RPM_REINSTALL_DATA_INTACT_OK"
'
echo "=== PODMAN FEDORA RPM LIFECYCLE QA (F13/X01): ALL PASSED ==="
