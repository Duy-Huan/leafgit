"""LeafGit: Local-first LaTeX authoring, GitHub version control, and Overleaf Free sync."""

import warnings

# Fedora's mcp and pydantic-settings warn about this on every command and in the server log.
warnings.filterwarnings("ignore", message=".*has an incomplete definition")

__version__ = "1.16.0"
