#!/bin/bash
# Install or update LeafGit on macOS:
#   curl -fsSL https://github.com/Duy-Huan/leafgit/releases/latest/download/install-macos.sh | bash
# It downloads the installer of the newest release, checks its sha256 against that release's
# SHA256SUMS and runs it with sudo. A file fetched by curl is not quarantined, so Gatekeeper
# does not ask about the unsigned package.
set -euo pipefail

downloads=${LEAFGIT_DOWNLOADS:-https://github.com/Duy-Huan/leafgit/releases/latest/download}

main() {
    local arch work line sha name missing=()
    if [ "$(uname -s)" != Darwin ]; then
        echo "This script is for macOS." >&2
        exit 1
    fi
    arch=$(uname -m)
    work=$(mktemp -d)
    # shellcheck disable=SC2064
    trap "rm -rf '$work'" EXIT
    curl -fsSL -o "$work/SHA256SUMS" "$downloads/SHA256SUMS"
    line=$(grep -E "^[0-9a-f]{64}  leafgit-[0-9.]+-macos-$arch\.pkg\$" "$work/SHA256SUMS") || {
        echo "The newest release has no installer for $arch." >&2
        exit 1
    }
    sha=${line%% *}
    name=${line##* }
    echo "Downloading $name..."
    curl -fsSL -o "$work/$name" "$downloads/$name"
    if [ "$(shasum -a 256 "$work/$name" | cut -d' ' -f1)" != "$sha" ]; then
        echo "The downloaded file does not match the release; nothing installed." >&2
        exit 1
    fi
    echo "Installing (macOS asks for your password)..."
    sudo installer -pkg "$work/$name" -target /
    for name in node git git-lfs gh rg tmux pdfinfo; do
        command -v "$name" >/dev/null 2>&1 || missing+=("$name")
    done
    if [ ${#missing[@]} -gt 0 ]; then
        echo
        echo "LeafGit also needs: ${missing[*]}. With Homebrew (https://brew.sh):"
        echo "  brew install node git git-lfs gh ripgrep tmux poppler hunspell"
    fi
    if ! command -v latexmk >/dev/null 2>&1 && [ ! -x /Library/TeX/texbin/latexmk ]; then
        echo
        echo "To compile, install TeX Live: brew install --cask mactex-no-gui"
    fi
    echo
    echo "Installed. Open a new terminal and run: lgit up"
}

main "$@"
