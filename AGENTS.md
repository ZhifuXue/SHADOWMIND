# AGENTS.md — Universal AI Harness Instructions for SHADOWMIND

This repository ships **SHADOWMIND**, an ultra-lightweight macOS self-learning desktop observer, progressive autopilot (`L0 -> L3`), daily TODO/briefing steward, and macOS computer-control MCP plugin.

## Supported Harnesses
- **Antigravity** (`adapters/antigravity/plugin.json`, `mcp_config.json`, `hooks.json`, `skills/shadowmind/SKILL.md`, `rules/shadowmind.md`)
- **JoyCode** (`adapters/joycode/joycode-mcp.json`, `agent-preset.json`, `skills/shadowmind/SKILL.md`, `rules/shadowmind-rule.md`)
- **Claude Code / Cursor / Codex / Windsurf / OpenCode** (`adapters/universal/mcp-universal.json`, `skills/shadowmind/SKILL.md`)

## Working Principles
1. Load `skills/shadowmind/SKILL.md` whenever interacting with SHADOWMIND tools.
2. Keep token usage low (`mode="micro"` / `"compact"`, progressive skill loading, `mac_ui_snapshot` before `mac_screenshot`).
3. Keep local storage tiny (`< 20 MB` rolling SQLite cap, zero persistent screenshots).
4. Respect privacy (ignore WeChat & JingMe casual chitchat; redact secrets locally) and security (native macOS popup confirmation at important nodes; L0–L3 progressive trust graduation).
