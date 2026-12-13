#!/usr/bin/env bash
# Build the .deb packages (amd64 and arm64) into dist/. Needs what build_rpm.sh needs.
# The Python libraries are bundled: Debian and Ubuntu lack some and ship others too old.
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

# shellcheck source=packaging/stage.sh
source packaging/stage.sh

# The Python versions the package accepts (nfpm-deb.yaml). Compiled modules carry the version
# in their file name, so one folder serves them all.
PYTHONS=(3.11 3.12 3.13 3.14)

for arch in ${LEAFGIT_DEB_ARCHS:-amd64 arm64}; do
    case $arch in
        amd64) machine=x86_64 ;;
        arm64) machine=aarch64 ;;
        *) echo "Unknown architecture: $arch" >&2; exit 1 ;;
    esac
    root=build/deb/root
    rm -rf build/deb
    mkdir -p "$root"
    for python in "${PYTHONS[@]}"; do
        python3 -m pip install --quiet --no-deps --no-compile --only-binary=:all: \
            --implementation cp --python-version "$python" \
            --platform "manylinux2014_$machine" --platform "manylinux_2_28_$machine" \
            --platform "manylinux_2_34_$machine" \
            --target "build/deb/py$python" -r packaging/python-requirements.txt
        cp -R "build/deb/py$python/." "$root/"
    done
    rm -rf "${root:?}/bin" # console scripts of the libraries; LeafGit's own commands are added by nfpm
    cp -R build/leafgit "$root/leafgit"
    cp -R build/plugins "$root/plugins"
    echo deb > "$root/install-kind"
    LEAFGIT_ARCH=$arch "${NFPM:-nfpm}" package --config nfpm-deb.yaml --packager deb --target dist
done
ls -l dist
