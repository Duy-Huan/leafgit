#!/usr/bin/env bash
# Real-network 2-container Podman Remote Server QA (LeafGit v1.20+).
#
# Launches two independent containers on an isolated Podman network (`leafgit-qa-net`):
#   1. leafgit-qa-host   — runs sshd + LeafGit installed directly on host (no Toolbx) + sample paper
#   2. leafgit-qa-client — registers leafgit-qa-host with toolbox="" (direct host), connects via
#                          real SSH + relay tunnel, lists remote projects, fetches remote main.tex,
#                          and disconnects cleanly.
#
# Always removes both containers, the network, and ephemeral SSH keys on EXIT.
set -euo pipefail

IMAGE="${LEAFGIT_QA_IMAGE:-registry.fedoraproject.org/fedora-toolbox:45}"
NET="leafgit-qa-net-$$"
HOST_CT="leafgit-qa-host-$$"
CLIENT_CT="leafgit-qa-client-$$"
BUILD_CT="leafgit-qa-build-$$"
RPM_PATH="${1:-}"
# In a Toolbx, podman may run on the host, which sees /tmp but not a TMPDIR inside the toolbox.
TMP_DIR="$(mktemp -d /tmp/lgit-podman-qa-XXXXXX)"

cleanup() {
  echo "=== Teardown Podman QA containers & network ==="
  podman rm -f "$HOST_CT" "$CLIENT_CT" "$BUILD_CT" >/dev/null 2>&1 || true
  podman network rm "$NET" >/dev/null 2>&1 || true
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

if [[ -z "$RPM_PATH" ]]; then
  echo "=== Downloading latest LeafGit RPM from GitHub Releases ==="
  gh release download --pattern "leafgit-*-1.noarch.rpm" --dir "$TMP_DIR"
  RPM_PATH="$(ls "$TMP_DIR"/leafgit-*-1.noarch.rpm | head -n 1)"
fi
[[ -f "$RPM_PATH" ]] || { echo "FAIL: RPM not found at $RPM_PATH" >&2; exit 1; }
echo "Using RPM: $RPM_PATH"

echo "=== [R01] Preparing cached Podman QA base image & isolated network ==="
RPM_TAG="$(basename "$RPM_PATH" .rpm | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9._-' '-')"
BASE_IMG="localhost/leafgit-qa-base:${RPM_TAG}"
if ! podman image exists "$BASE_IMG"; then
  # Keep one cached base image: drop those of older RPMs (4-5 GB each).
  podman images --format '{{.Repository}}:{{.Tag}}' | grep '^localhost/leafgit-qa-base:' |
    grep -vxF "$BASE_IMG" | xargs -r podman rmi -f >/dev/null 2>&1 || true
  podman run -d --name "$BUILD_CT" "$IMAGE" sleep infinity >/dev/null
  podman cp "$RPM_PATH" "$BUILD_CT:/tmp/leafgit.rpm"
  podman exec "$BUILD_CT" bash -c '
    set -euo pipefail
    dnf -y --setopt=install_weak_deps=False --nodocs install /tmp/leafgit.rpm openssh-server openssh-clients >/tmp/dnf.log 2>&1 || { tail -n 30 /tmp/dnf.log; exit 1; }
    rm -f /tmp/leafgit.rpm /tmp/dnf.log
  '
  podman commit "$BUILD_CT" "$BASE_IMG" >/dev/null
  podman rm -f "$BUILD_CT" >/dev/null
fi

ssh-keygen -t ed25519 -N "" -f "$TMP_DIR/qa_id_ed25519" -C "leafgit-qa@client" >/dev/null
podman network create "$NET" >/dev/null

podman run -d --name "$HOST_CT" --hostname leafgit-qa-host --network "$NET" \
  "$BASE_IMG" sleep infinity >/dev/null

podman run -d --name "$CLIENT_CT" --hostname leafgit-qa-client --network "$NET" \
  "$BASE_IMG" sleep infinity >/dev/null

podman cp "$TMP_DIR/qa_id_ed25519.pub" "$HOST_CT:/tmp/qa_key.pub"
podman cp "$TMP_DIR/qa_id_ed25519" "$CLIENT_CT:/tmp/qa_key"

echo "=== Configuring sshd + LeafGit server on host & SSH client ==="
podman exec "$HOST_CT" bash -c '
  set -euo pipefail
  ssh-keygen -A >/dev/null 2>&1
  mkdir -p /root/.ssh /run/sshd
  cp /tmp/qa_key.pub /root/.ssh/authorized_keys
  chmod 700 /root/.ssh && chmod 600 /root/.ssh/authorized_keys
  sed -i "s/^#*PermitRootLogin.*/PermitRootLogin prohibit-password/" /etc/ssh/sshd_config
  echo "PermitRootLogin prohibit-password" >> /etc/ssh/sshd_config
  /usr/sbin/sshd
  git config --global user.name "Remote Host QA"
  git config --global user.email "host@leafgit.local"
  mkdir -p /root/papers
  lgit new remote-paper --template article --parent /root/papers --no-memory >/dev/null
  lgit up >/dev/null
  echo "HOST_READY: $(lgit --version)"
'

podman exec "$CLIENT_CT" bash -c '
  set -euo pipefail
  mkdir -p /root/.ssh
  cp /tmp/qa_key /root/.ssh/id_ed25519
  chmod 700 /root/.ssh && chmod 600 /root/.ssh/id_ed25519
  ssh-keyscan -H leafgit-qa-host >> /root/.ssh/known_hosts 2>/dev/null
  echo "CLIENT_READY: $(lgit --version)"
'

echo "=== [R02-R06] Running end-to-end Remote Server checks over leafgit-qa-net ==="
podman exec "$CLIENT_CT" python3 - <<'PY'
import json
import time
import urllib.request
from pathlib import Path
from leafgit import remote

cfg = Path("/root/.config/leafgit")
cfg.mkdir(parents=True, exist_ok=True)

# R02: Register direct-host server (toolbox="" — no Toolbx on remote host!)
r = remote.add_remote(cfg, "qa-host", "leafgit-qa-host", "root", network="manual", toolbox="")
assert r.toolbox == "", f"Expected empty toolbox, got {r.toolbox!r}"
print("[PASS] [R02] Registered qa-host with toolbox='' (direct host)")

# R03: Real SSH probe over leafgit-qa-net
st = remote.status(cfg, "qa-host")
assert st["name"] == "qa-host" and st["toolbox"] == "", st
print("[PASS] [R03] Direct-host status verified:", st["address"])

# R04: Connect SSH relay tunnel & verify remote projects list
conn = remote.connect(cfg, "qa-host")
assert conn.get("connected"), f"Connect failed: {conn}"
port = conn["port"]
print(f"[PASS] [R04] Real SSH relay tunnel established on localhost:{port}")

projs = remote.remote_projects(cfg, "qa-host")
names = [p["name"] for p in projs]
assert "remote-paper" in names, f"Expected remote-paper in {projs}"
print(f"[PASS] [R04] Remote projects listed over tunnel: {names}")

# R05: Read main.tex & compile real PDF on remote host through the live relay tunnel
token = (cfg / "remotes" / "qa-host.token").read_text(encoding="utf-8").strip()
headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
req = urllib.request.Request(
    f"http://127.0.0.1:{port}/api/files/content?path=main.tex",
    headers=headers,
)
with urllib.request.urlopen(req, timeout=10) as resp:
    assert resp.status == 200
    body = json.loads(resp.read().decode("utf-8"))
    assert "\\documentclass" in str(body), f"Unexpected content: {body}"
print("[PASS] [R05] Fetched remote main.tex through SSH relay tunnel (HTTP 200)")

comp_req = urllib.request.Request(
    f"http://127.0.0.1:{port}/api/compile",
    data=b"{}",
    headers=headers,
    method="POST",
)
with urllib.request.urlopen(comp_req, timeout=90) as resp:
    assert resp.status == 200
    comp = json.loads(resp.read().decode("utf-8"))
    assert comp.get("success"), f"Remote compile failed: {comp}"
pdf_req = urllib.request.Request(f"http://127.0.0.1:{port}/api/pdf", headers=headers)
with urllib.request.urlopen(pdf_req, timeout=15) as resp:
    assert resp.status == 200 and resp.read(8).startswith(b"%PDF-")
print("[PASS] [R05] Remote pdflatex compile + PDF fetch over SSH relay tunnel (HTTP 200)")

# R06: Clean disconnect
remote.disconnect(cfg, "qa-host")
after = remote.status(cfg, "qa-host")
assert not after["connected"], f"Still connected: {after}"
print("[PASS] [R06] Disconnected cleanly")
PY

echo "=== PODMAN 2-CONTAINER REMOTE SERVER QA: ALL PASSED ==="
