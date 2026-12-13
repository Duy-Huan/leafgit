#!/usr/bin/env bash
# Build the macOS installer for this Mac's architecture into dist/ (unsigned: there is no paid
# developer account). Needs what build_rpm.sh needs, and Apple's pkgbuild.
# It carries its own Python (python-build-standalone) with LeafGit's libraries, because macOS
# ships none that is new enough.
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

# shellcheck source=packaging/stage.sh
source packaging/stage.sh

PYTHON_VERSION=3.13.18
PYTHON_BUILD=20261208
case $(uname -m) in
    arm64)
        arch=arm64
        triple=aarch64-apple-darwin
        sha256=84822e190b61355cb221ae0f376a29e386f0017e908876914c6bc0a15886b45a
        ;;
    x86_64)
        arch=x86_64
        triple=x86_64-apple-darwin
        sha256=6680a3d717b40d522eb4b5bc3ee564b12d78e1b9dfb4a04630d8f158640aa1d0
        ;;
    *)
        echo "Unknown architecture: $(uname -m)" >&2
        exit 1
        ;;
esac

root=build/pkg/payload/usr/local/lib/leafgit
bin=build/pkg/payload/usr/local/bin
rm -rf build/pkg
mkdir -p "$root" "$bin" build/pkg/scripts

archive=cpython-$PYTHON_VERSION+$PYTHON_BUILD-$triple-install_only_stripped.tar.gz
curl -fsSL -o "build/pkg/$archive" \
    "https://github.com/astral-sh/python-build-standalone/releases/download/$PYTHON_BUILD/$archive"
echo "$sha256  build/pkg/$archive" | shasum -a 256 -c -
tar -xzf "build/pkg/$archive" -C "$root" # makes $root/python

"$root/python/bin/python3" -m pip install --quiet --no-deps --no-compile --only-binary=:all: \
    --target "$root" -r packaging/python-requirements.txt
rm -rf "${root:?}/bin"
cp -R build/leafgit "$root/leafgit"
cp -R build/plugins "$root/plugins"
cp -R vscode-extension "$root/vscode-extension"
cp -R global-skills "$root/global-skills"
echo macos > "$root/install-kind"
cp packaging/lgit.py "$root/lgit.py"
cp packaging/macos/uninstall.sh "$root/uninstall.sh"
mkdir "$root/bin"
# The launchers must run with the bundled Python, not with /usr/bin/python3.
for name in overleaf notebooklm; do
    {
        echo '#!/usr/local/lib/leafgit/python/bin/python3'
        tail -n +2 "packaging/$name.py"
    } > "$root/bin/$name"
done
cp packaging/macos/lgit "$bin/lgit"
ln -s lgit "$bin/leafgit"
chmod 0755 "$bin/lgit" "$root/lgit.py" "$root/uninstall.sh" "$root"/bin/*
cp packaging/macos/preinstall build/pkg/scripts/preinstall
chmod 0755 build/pkg/scripts/preinstall

pkgbuild --root build/pkg/payload --scripts build/pkg/scripts \
    --identifier io.github.duy-huan.leafgit --version "$LEAFGIT_VERSION" \
    --install-location / "dist/leafgit-$LEAFGIT_VERSION-macos-$arch.pkg"
cp packaging/macos/install.sh dist/install-macos.sh
ls -l dist
