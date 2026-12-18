#!/usr/bin/env bash
# SHADOWMIND · macOS 零干扰一键安装与无损覆盖升级脚本
# 适用架构: Apple Silicon (M1–M4) & Intel Mac (macOS 12+)
# 适用 AI Harness: Antigravity · JoyCode · Claude Code · Cursor · Codex · Windsurf · 任意 MCP 客户端
#
# 一行命令直装 (零浏览器隔离标记 · 无需 sudo · 100% 保留 ~/.shadowmind 记忆与技能):
#   curl -fsSL https://zhifuxue.github.io/SHADOWMIND/install.sh | bash
set -euo pipefail

VERSION="1.0.0"
REPO_SLUG="ZhifuXue/SHADOWMIND"
ARCHIVE_URL="https://github.com/${REPO_SLUG}/archive/refs/heads/main.tar.gz"
HOME_DATA="${SHADOWMIND_HOME:-$HOME/.shadowmind}"
APP_DIR="${HOME_DATA}/app"
BIN_DIR="${HOME_DATA}/bin"
CFG_EXPORT_DIR="${HOME_DATA}/harness-configs"
LOCAL_BIN="${HOME}/.local/bin"
PLIST_PATH="${HOME}/Library/LaunchAgents/com.zhifuxue.shadowmind.daemon.plist"

OS_NAME="$(uname -s)"
ARCH_NAME="$(uname -m)"

echo "================================================================"
echo "  SHADOWMIND v${VERSION} · 跨 Harness 自学习工作副驾 & macOS 接管引擎"
echo "  系统: ${OS_NAME} (${ARCH_NAME}) · 零依赖 · <20MB 存储上限 · 低 Token 预算"
echo "================================================================"

if ! command -v python3 >/dev/null 2>&1; then
  echo "❌ 未检测到 python3。请先安装 Xcode Command Line Tools (xcode-select --install) 或 Homebrew Python 3。"
  exit 1
fi

PY_BIN="$(command -v python3)"
echo "==> [1/6] 准备安装目录 (${HOME_DATA})，100% 保留已有记忆、TODO 与已学技能..."
mkdir -p "$HOME_DATA" "$BIN_DIR" "$CFG_EXPORT_DIR" "$LOCAL_BIN" "${HOME_DATA}/logs" "${HOME_DATA}/tmp"

# Locate local source if run from a cloned repo / extracted tarball; otherwise download cleanly via curl
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/shadowmind-install.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

SRC_ROOT=""
if [ -n "$SCRIPT_DIR" ] && [ -f "${SCRIPT_DIR}/shadowmind/mcp_server.py" ]; then
  SRC_ROOT="$SCRIPT_DIR"
  echo "    ✓ 使用本地源码包: ${SRC_ROOT}"
elif [ -n "$SCRIPT_DIR" ] && [ -f "${SCRIPT_DIR}/../shadowmind/mcp_server.py" ]; then
  SRC_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
  echo "    ✓ 使用本地源码包: ${SRC_ROOT}"
else
  echo "==> [2/6] 正在通过 curl 拉取最新 SHADOWMIND 发行包（无浏览器隔离标记）..."
  curl -fL --progress-bar "$ARCHIVE_URL" -o "${TMP_DIR}/shadowmind.tar.gz"
  mkdir -p "${TMP_DIR}/extract"
  tar -xzf "${TMP_DIR}/shadowmind.tar.gz" -C "${TMP_DIR}/extract"
  SRC_ROOT="$(find "${TMP_DIR}/extract" -maxdepth 2 -name "pyproject.toml" -exec dirname {} \; | head -n 1)"
  if [ -z "$SRC_ROOT" ] || [ ! -f "${SRC_ROOT}/shadowmind/mcp_server.py" ]; then
    echo "❌ 下载的压缩包结构异常，请检查网络后重试。"
    exit 1
  fi
fi

# Atomic replacement of app code only (never touches shadowmind.db / config.json / learned_skills / persona.md)
rm -rf "${APP_DIR}.new"
mkdir -p "${APP_DIR}.new"
cp -R "${SRC_ROOT}/shadowmind" "${APP_DIR}.new/"
cp -R "${SRC_ROOT}/skills" "${APP_DIR}.new/"
cp -R "${SRC_ROOT}/adapters" "${APP_DIR}.new/"
cp -R "${SRC_ROOT}/swift" "${APP_DIR}.new/"
cp -R "${SRC_ROOT}/scripts" "${APP_DIR}.new/"
[ -f "${SRC_ROOT}/AGENTS.md" ] && cp "${SRC_ROOT}/AGENTS.md" "${APP_DIR}.new/"
[ -f "${SRC_ROOT}/README.md" ] && cp "${SRC_ROOT}/README.md" "${APP_DIR}.new/"
[ -f "${SRC_ROOT}/pyproject.toml" ] && cp "${SRC_ROOT}/pyproject.toml" "${APP_DIR}.new/"
if [ -f "${SRC_ROOT}/build-meta.json" ]; then
  cp "${SRC_ROOT}/build-meta.json" "${APP_DIR}.new/build-meta.json"
elif [ -f "${SRC_ROOT}/release-manifest.json" ]; then
  cp "${SRC_ROOT}/release-manifest.json" "${APP_DIR}.new/build-meta.json"
else
  printf '{"version":"%s","buildTimestamp":%s}\n' "$VERSION" "$(date +%s)" > "${APP_DIR}.new/build-meta.json"
fi
rm -rf "$APP_DIR"
mv "${APP_DIR}.new" "$APP_DIR"

echo "==> [3/6] 编译 macOS 原生无障碍/鼠标键盘桥接器与命令行入口..."
if [ "$OS_NAME" = "Darwin" ] && command -v swiftc >/dev/null 2>&1; then
  if swiftc -O "${APP_DIR}/swift/MacBridge.swift" -o "${BIN_DIR}/shadowmind-macbridge" 2>/dev/null; then
    chmod +x "${BIN_DIR}/shadowmind-macbridge"
    xattr -cr "${BIN_DIR}/shadowmind-macbridge" 2>/dev/null || true
    codesign --force --sign - "${BIN_DIR}/shadowmind-macbridge" >/dev/null 2>&1 || true
    echo "    ✓ 原生 Swift Bridge 编译成功 (${BIN_DIR}/shadowmind-macbridge)"
  else
    echo "    ℹ Swift 编译跳过，将自动使用 macOS 内置 osascript 引擎"
  fi
else
  echo "    ℹ 未检测到 swiftc 或非 macOS，将自动使用系统兼容模式"
fi

# Create crisp wrapper executables
cat > "${BIN_DIR}/shadowmind" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="${APP_DIR}\${PYTHONPATH:+:\$PYTHONPATH}"
export SHADOWMIND_HOME="${HOME_DATA}"
exec "${PY_BIN}" -m shadowmind.cli "\$@"
EOF
cat > "${BIN_DIR}/shadowmind-mcp" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="${APP_DIR}\${PYTHONPATH:+:\$PYTHONPATH}"
export SHADOWMIND_HOME="${HOME_DATA}"
exec "${PY_BIN}" -m shadowmind.mcp_server "\$@"
EOF
cat > "${BIN_DIR}/shadowmind-daemon" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="${APP_DIR}\${PYTHONPATH:+:\$PYTHONPATH}"
export SHADOWMIND_HOME="${HOME_DATA}"
exec "${PY_BIN}" -m shadowmind.daemon "\$@"
EOF
chmod +x "${BIN_DIR}/shadowmind" "${BIN_DIR}/shadowmind-mcp" "${BIN_DIR}/shadowmind-daemon"
ln -sf "${BIN_DIR}/shadowmind" "${LOCAL_BIN}/shadowmind"
ln -sf "${BIN_DIR}/shadowmind-mcp" "${LOCAL_BIN}/shadowmind-mcp"
ln -sf "${BIN_DIR}/shadowmind-daemon" "${LOCAL_BIN}/shadowmind-daemon"

# Initialize default config & compact SQLite DB
"${BIN_DIR}/shadowmind" status >/dev/null

echo "==> [4/6] 自动生成并注入 Antigravity · JoyCode · 通用 AI Harness 配置..."
PYTHONPATH="${APP_DIR}" SHADOWMIND_HOME="${HOME_DATA}" "${PY_BIN}" - <<PYEOF
import json, os, shutil
from pathlib import Path

home = Path.home()
data_dir = Path("${HOME_DATA}")
app_dir = Path("${APP_DIR}")
mcp_bin = str(Path("${BIN_DIR}") / "shadowmind-mcp")
export_dir = Path("${CFG_EXPORT_DIR}")
skill_src = app_dir / "skills" / "shadowmind" / "SKILL.md"
ag_rule_src = app_dir / "adapters" / "antigravity" / "rules" / "shadowmind.md"
jc_rule_src = app_dir / "adapters" / "joycode" / "rules" / "shadowmind-rule.md"

mcp_entry = {
    "command": mcp_bin,
    "args": [],
    "env": {
        "SHADOWMIND_HOME": str(data_dir),
    },
}

def merge_mcp_json(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            shutil.copy2(path, path.with_suffix(".json.bak"))
            data = {}
    if not isinstance(data, dict):
        data = {}
    servers = data.setdefault("mcpServers", {})
    if isinstance(servers, dict):
        servers["shadowmind"] = mcp_entry
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

# 1) Export resolved copy-pasteable configs for EVERY harness into ~/.shadowmind/harness-configs/
resolved_mcp = {"mcpServers": {"shadowmind": mcp_entry}}
for name in ("antigravity-mcp.json", "joycode-mcp.json", "universal-mcp.json"):
    (export_dir / name).write_text(json.dumps(resolved_mcp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

# 2) Antigravity global installation (~/.gemini/config/)
ag_cfg = home / ".gemini" / "config"
ag_plugin = ag_cfg / "plugins" / "shadowmind"
(ag_plugin / "skills" / "shadowmind").mkdir(parents=True, exist_ok=True)
(ag_plugin / "rules").mkdir(parents=True, exist_ok=True)
shutil.copy2(app_dir / "adapters" / "antigravity" / "plugin.json", ag_plugin / "plugin.json")
shutil.copy2(app_dir / "adapters" / "antigravity" / "hooks.json", ag_plugin / "hooks.json")
shutil.copy2(skill_src, ag_plugin / "skills" / "shadowmind" / "SKILL.md")
shutil.copy2(ag_rule_src, ag_plugin / "rules" / "shadowmind.md")
(ag_plugin / "mcp_config.json").write_text(json.dumps(resolved_mcp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

# Also place skill in global Antigravity discovery path & merge global mcp_config.json
(ag_cfg / "skills" / "shadowmind").mkdir(parents=True, exist_ok=True)
shutil.copy2(skill_src, ag_cfg / "skills" / "shadowmind" / "SKILL.md")
merge_mcp_json(ag_cfg / "mcp_config.json")
print("    ✓ Antigravity 插件、Skill 与 MCP 已就绪 (~/.gemini/config/)")

# 3) JoyCode / JoyCoder global installation
for jc_dir_name, mcp_fname in ((".joycode", "mcp.json"), (".joycoder", "joycoder-mcp.json")):
    jc_dir = home / jc_dir_name
    (jc_dir / "skills" / "shadowmind").mkdir(parents=True, exist_ok=True)
    (jc_dir / "rules").mkdir(parents=True, exist_ok=True)
    shutil.copy2(skill_src, jc_dir / "skills" / "shadowmind" / "SKILL.md")
    shutil.copy2(jc_rule_src, jc_dir / "rules" / "shadowmind-rule.md")
    merge_mcp_json(jc_dir / mcp_fname)
print("    ✓ JoyCode / JoyCoder MCP、Skill 与规则已就绪 (~/.joycode/ & ~/.joycoder/)")

# 4) Auto-wire other detected AI harnesses (Claude Code / Cursor / Codex / Windsurf)
wired = []
for label, root, skill_rel, mcp_rel in [
    ("Claude Code", home / ".claude", "skills/shadowmind/SKILL.md", "mcp.json"),
    ("Cursor", home / ".cursor", "skills/shadowmind/SKILL.md", "mcp.json"),
    ("Codex", home / ".codex", "skills/shadowmind/SKILL.md", ""),
]:
    if root.exists():
        sp = root / skill_rel
        sp.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(skill_src, sp)
        if mcp_rel:
            merge_mcp_json(root / mcp_rel)
        wired.append(label)
if wired:
    print("    ✓ 同时已自动接入其他已安装 Harness:", ", ".join(wired))
PYEOF

echo "==> [5/6] 配置 macOS 极低功耗后台守护进程 (launchd · ProcessType=Background · Nice=15)..."
if [ "$OS_NAME" = "Darwin" ]; then
  mkdir -p "${HOME}/Library/LaunchAgents"
  cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.zhifuxue.shadowmind.daemon</string>
  <key>ProgramArguments</key>
  <array>
    <string>${BIN_DIR}/shadowmind-daemon</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>SHADOWMIND_HOME</key>
    <string>${HOME_DATA}</string>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ProcessType</key>
  <string>Background</string>
  <key>LowPriorityIO</key>
  <true/>
  <key>Nice</key>
  <integer>15</integer>
  <key>StandardOutPath</key>
  <string>${HOME_DATA}/logs/daemon.out.log</string>
  <key>StandardErrorPath</key>
  <string>${HOME_DATA}/logs/daemon.err.log</string>
</dict>
</plist>
EOF
  launchctl bootout "gui/$(id -u)" "$PLIST_PATH" >/dev/null 2>&1 || true
  launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH" >/dev/null 2>&1 || launchctl load -w "$PLIST_PATH" >/dev/null 2>&1 || true
  echo "    ✓ 后台静默观察与早晚报守护进程已启动（不占焦、不卡顿）"
else
  echo "    ℹ 非 macOS 环境跳过 launchd 注册（可随时手动运行 ${BIN_DIR}/shadowmind-daemon）"
fi

echo "==> [6/6] 安装完成！"
echo "----------------------------------------------------------------"
echo "  ✓ 数据与记忆目录: ${HOME_DATA} (上限 20MB 自动裁剪，零截图囤积)"
echo "  ✓ 一键体检命令:   ${BIN_DIR}/shadowmind doctor"
echo "  ✓ 晨间/晚间梳理:  ${BIN_DIR}/shadowmind morning --popup"
echo "  ✓ JoyCode MCP JSON（可直接粘贴到 MCP 市场 -> 全局配置）:"
echo "      ${CFG_EXPORT_DIR}/joycode-mcp.json"
if [ "$OS_NAME" = "Darwin" ]; then
  echo ""
  echo "  ⚡ macOS 首次权限提示（仅需授权一次，10 秒搞定）："
  echo "     系统设置 → 隐私与安全性 →「辅助功能 (Accessibility)」"
  echo "     勾选 Terminal / iTerm2（或 Antigravity / JoyCode），即可开启精准窗口感知与安全桌面接管。"
fi
echo "----------------------------------------------------------------"
