#!/usr/bin/python3
"""The `notebooklm` command: runs the notebooklm plugin in use (shipped or updated)."""

import os
import sys

root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, root)

from leafgit.plugins import plugin  # noqa: E402

sys.path.insert(0, str(plugin("notebooklm").folder / "vendor"))

from notebooklm.notebooklm_cli import main  # noqa: E402

sys.exit(main())
