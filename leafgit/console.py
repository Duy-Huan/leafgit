"""The console of the command line: LeafGit's own colours, and every other bracket as it is.

Rich takes any `[word]` for a style and drops it. Papers are full of them: a citation key, the
`[t]` of a figure, a commit called "[WIP] ...".
"""

from __future__ import annotations

import re
from typing import Any

from rich import console as rich_console
from rich.text import Text

_OURS_RE = re.compile(r"(\[/?(?:(?:bold|dim) )?(?:bold|dim|red|green|yellow|cyan)\])")
# Rich's own escapes do not come back the same ("\\\\[2pt]" loses a backslash), so these two
# characters are out of its sight while it reads the styles.
_HIDE = str.maketrans("[\\", "")
_SHOW = str.maketrans("", "[\\")


class Console(rich_console.Console):
    def __init__(self, **options: Any) -> None:
        super().__init__(emoji=False, **options)  # nor is ":key:" a picture

    def render_str(self, text: str, **options: Any) -> Text:
        if options.get("markup") is False:
            return super().render_str(text, **options)
        parts = _OURS_RE.split(text)
        parts[::2] = [part.translate(_HIDE) for part in parts[::2]]
        found = super().render_str("".join(parts), **options)
        found.plain = found.plain.translate(_SHOW)
        return found
