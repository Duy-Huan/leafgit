#!/bin/sh
# rpm gives 0 on removal and 1 on upgrade; dpkg gives "remove", "purge", "upgrade", ... Neither
# package manager tracks these: plugin updates, and the bytecode Python writes when LeafGit or a
# plugin was run as root.
case "$1" in
0 | remove | purge)
    rm -rf /var/lib/leafgit
    if [ -d /usr/lib/leafgit ]; then
        find /usr/lib/leafgit -name __pycache__ -type d -prune -exec rm -rf {} +
        find /usr/lib/leafgit -depth -type d -empty -delete
    fi
    ;;
esac
exit 0
