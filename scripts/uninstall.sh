#!/usr/bin/env bash
# SHADOWMIND Clean Uninstaller (optionally preserves learned skills & memory DB)
set -euo pipefail

HOME_DATA="${SHADOWMIND_HOME:-$HOME/.shadowmind}"
PLIST_PATH="${HOME}/Library/LaunchAgents/com.zhifuxue.shadowmind.daemon.plist"

echo "==> 正在停止 SHADOWMIND 后台守护进程..."
if [ "$(uname -s)" = "Darwin" ] && [ -f "$PLIST_PATH" ]; then
  launchctl bootout "gui/$(id -u)" "$PLIST_PATH" >/dev/null 2>&1 || launchctl unload -w "$PLIST_PATH" >/dev/null 2>&1 || true
  rm -f "$PLIST_PATH"
fi

rm -f "$HOME/.local/bin/shadowmind" "$HOME/.local/bin/shadowmind-mcp" "$HOME/.local/bin/shadowmind-daemon"
rm -rf "${HOME_DATA}/app" "${HOME_DATA}/bin" "${HOME_DATA}/tmp"

if [ "${1:-}" = "--purge" ]; then
  rm -rf "$HOME_DATA"
  echo "✓ 已彻底卸载并清空全部本地数据 (${HOME_DATA})"
else
  echo "✓ 已卸载程序与后台进程。你的记忆库与已学技能仍保留在 ${HOME_DATA}（如需彻底清空请加 --purge）。"
fi
