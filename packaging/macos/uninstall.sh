#!/bin/bash
# Remove LeafGit from this Mac: sudo /usr/local/lib/leafgit/uninstall.sh
# Settings, sign-ins and papers in your home folder stay. Run `lgit down` first.
set -euo pipefail

root=${LEAFGIT_UNINSTALL_ROOT:-} # tests point this at a folder
if [ -z "$root" ] && [ "$(id -u)" != 0 ]; then
    echo "Run it with sudo: sudo /usr/local/lib/leafgit/uninstall.sh" >&2
    exit 1
fi
rm -f "$root/usr/local/bin/lgit" "$root/usr/local/bin/leafgit"
rm -rf "$root/usr/local/lib/leafgit" "$root/var/lib/leafgit"
if [ -z "$root" ]; then
    pkgutil --forget io.github.duy-huan.leafgit >/dev/null 2>&1 || true
fi
echo "LeafGit was removed. Your settings (~/.config/leafgit) and papers are untouched."
