#!/usr/bin/env bash
# The whole QA of the installed package: bash qa/run_installed_all.sh <version> [folder for the logs]
# It tests with the files of the released tag, not with this tree. Needs `gh`, podman and .venv.
set -u
V=${1:?usage: run_installed_all.sh <version> [folder]}
W=$(cd "$(dirname "$0")/.." && pwd)
OUT=${2:-/tmp/leafgit-installed-$V}
[ "$(rpm -q --qf '%{VERSION}' leafgit)" = "$V" ] || { echo "installed is $(rpm -q leafgit), not $V"; exit 1; }
mkdir -p "$OUT/src" "$OUT/rpm"
cd "$W" && git fetch -q --tags origin && git archive "v$V" | tar -x -C "$OUT/src" || exit 1
gh release download "v$V" --clobber --pattern "leafgit-*-1.noarch.rpm" --dir "$OUT/rpm" || exit 1
# shellcheck disable=SC1091
source "$W/.venv/bin/activate"
cd "$OUT/src" || exit 1

part() { # part <name> <command...>: its output goes to a file, the end of it to the screen
    local name=$1; shift
    "$@" > "$OUT/$name.log" 2>&1
    echo "$name: exit $? | $(tail -1 "$OUT/$name.log" | cut -c1-200)"
}
# The first three do not get in each other's way. Stress measures speed, so it runs alone.
part installed python qa/run_installed_qa.py --expected-version "$V" &
part minor-real python3 tests/qa/minor_real.py --lgit-bin /usr/bin/lgit &
part podman bash qa/podman_remote_qa.sh "$OUT/rpm/leafgit-$V-1.noarch.rpm" &
wait
part stress python qa/run_stress_qa.py --lgit-bin /usr/bin/lgit
export LEAFGIT_LIB=/usr/lib/leafgit PYTHONPATH=/usr/lib/leafgit
part matrix python tests/qa/run_matrix.py --out "$OUT/matrix"
grep -E "FAIL|cases,|^matrix" "$OUT/matrix.log" | cut -c1-200
grep -E "READY|PASSED|FAIL" "$OUT/podman.log" | tail -8
echo "base images left (remove them): $(podman images --format '{{.Repository}}:{{.Tag}}' | grep -c leafgit-qa)"
echo "logs: $OUT"
