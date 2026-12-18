#!/usr/bin/env bash
# SHADOWMIND macOS 双击一键安装向导 (Double-Click Finder Installer)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "================================================================"
echo "  SHADOWMIND · macOS 双击一键安装向导"
echo "================================================================"

if [ -f "${SCRIPT_DIR}/install.sh" ]; then
  bash "${SCRIPT_DIR}/install.sh"
elif [ -f "${SCRIPT_DIR}/../install.sh" ]; then
  bash "${SCRIPT_DIR}/../install.sh"
else
  echo "==> 正在从官方门户拉取最新安装脚本..."
  curl -fsSL "https://zhifuxue.github.io/SHADOWMIND/install.sh" | bash
fi

echo ""
echo "按回车键关闭窗口..."
read -r _
