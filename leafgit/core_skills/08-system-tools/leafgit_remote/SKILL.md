---
name: leafgit_remote
description: "Protocol for /leafgit-remote: bind a remote session to LeafGit and stream progress."
---

# LeafGit Remote-Session Sync Skill (`/leafgit-remote`)

## Mandatory Protocol when `/leafgit-remote` is Invoked
1. Immediately call MCP tool `bind_remote_session(provider, session_title, remote_url, native_session_id, model_name)` so this live session is mapped in real time to LeafGit Web UI Tab 5 and `.paper_materials/agent_sessions/active_remotes.json`.
2. If the user also ran `/remote-control` (Claude Web / Antigravity Web), pass that official remote URL in `remote_url` so both Web UIs stay linked simultaneously.
3. After every substantive LaTeX edit or milestone, call `push_remote_turn(...)` (or rely on the installed Claude Code Hook) to stream progress live to LeafGit.
