"""Run `lgit update` where there is no terminal, and say yes to it.

Updates of the plugins are left to the author.
"""

import os
import pty
import select
import sys
import time

QUESTIONS = (b"[y/N]:", b"[y/N]", b"[Y/n]:", b"[Y/n]")


def main() -> int:
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp("lgit", ["lgit", "update", "--no-plugins", *sys.argv[1:]])
    said, end = b"", time.monotonic() + 1500
    while time.monotonic() < end:
        if not select.select([fd], [], [], 1)[0]:
            continue
        try:
            data = os.read(fd, 4096)
        except OSError:  # it has ended
            break
        if not data:
            break
        sys.stdout.buffer.write(data)
        sys.stdout.flush()
        said = (said + data)[-300:]
        if said.rstrip().endswith(QUESTIONS):
            os.write(fd, b"y\n")
            said = b""
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


if __name__ == "__main__":
    raise SystemExit(main())
