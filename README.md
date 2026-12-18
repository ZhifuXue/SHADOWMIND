# SHADOWMIND · 影脑

> 跨 **Antigravity · JoyCode · Claude Code · Cursor · Codex** 等所有 AI Harness 的 **macOS 自学习工作副驾、早晚待办管家与 L0→L3 渐进桌面接管引擎**。

- **在线安装门户**：https://zhifuxue.github.io/SHADOWMIND/
- **GitHub 开源仓库 (MIT)**：https://github.com/ZhifuXue/SHADOWMIND
- **Google Drive 云盘镜像**：https://drive.google.com/drive/folders/1L46Tl-718PYEVJ3N15cg4sTb9zWs_B_1

---

## 核心特性

1. **零干扰 · 极低磁盘与 CPU 占用**
   - 纯 Python 3 标准库 + 轻量原生 Swift 无障碍桥接（`swift/MacBridge.swift`），无需重型 Electron / 第三方 pip 依赖。
   - **绝不囤积截图**：仅采集紧凑的语义文本（当前应用、窗口标题、Chrome 工作标签 URL、京Me工作消息摘要），连续相同状态自动合并时长，SQLite FTS5 数据库硬上限 **20 MB**（7 天外原始事件在蒸馏为长期技能后自动裁剪压缩）。
   - macOS `launchd` 以 `ProcessType=Background`、`Nice=15`、`LowPriorityIO=true` 静默运行，空闲自动降频，绝不抢占鼠标键盘焦点。
2. **严格默认拒绝闲聊与私人隐私（Fail-Closed，非工作绝不落库）**
   - 默认监控：**京Me (JingMe)**、**IntelliJ IDEA**、**JoyCode**、**Google Chrome（工作域名）**、**Antigravity**。
   - **零 Token 默认拒绝策略**：严禁读取和保存**微信 (WeChat)**、密码管理器、隐私/无痕窗口；**京Me 聊天必须零私人/家庭/健康/消费/闲聊词且命中明确工作信号（或技术单号/PR/报错）才会保留**，拿不准的普通对话当场丢弃绝不落库；连实时 `mac_ui_snapshot` 也会逐条清洗闲聊气泡，并提供 `shadowmind purge --match "关键词"` 一键清除。
3. **自动巡检 + 检测到升级主动弹窗**
   - 后台每 4 小时自动比对「版本号 + 构建时间戳」（双重校验），一旦发现新版立即**主动弹出 macOS 原生确认窗**（`立即无损升级` / `稍后提醒` / `忽略此版本`），升级 100% 保留已有记忆、TODO、已学 Skill 与信任账本。
4. **普适且实用的自学习 Skill 体系（`skills/shadowmind/SKILL.md`）**
   - 5 步掌控闭环：`感知 -> 检索长期记忆 -> 跨应用查证方案 -> 分级确认执行 -> 立即从修改差异中沉淀 Skill`。
   - 自动挖掘跨应用高频工作流（如 `京Me告警 -> Chrome监控 -> IntelliJ排查 -> JoyCode修复 -> 京Me回复`），写入 `~/.shadowmind/learned_skills/*.md` 并同步 `SKILL_INDEX.md`，**在 Antigravity 里学到的经验，切换到 JoyCode 立即可用**。
5. **给没有电脑操控能力的 Harness 补齐 macOS 操控工具**
   - 内置 20 个标准 MCP 工具（支持换行 JSON-RPC 与 `Content-Length` 双帧协议），包含 `mac_ui_snapshot`（优先无障碍结构树，比截图省 ~10 倍 Token）、`mac_screenshot`（按需压缩 JPEG 用完即删）、`mac_focus_app`、`mac_click`、`mac_type_text`（保留原剪贴板的中文安全输入）、`mac_hotkey`、`mac_scroll`、`mac_draft_or_send_jingme`。
6. **每日早晚报 + 自动记待办 + 重要节点原生弹窗确认（L0 → L3 渐进接管）**
   - 工作流中自动识别 `@我`、DDL、报错、评审、PR 等动作信号记录到 TODO 库。
   - **09:15 晨间梳理**：自动汇总逾期/今日待办、京Me未闭环工作消息与昨日上下文并弹窗提醒。
   - **18:45 晚间复盘**：统计今日投入、蒸馏新技能、梳理明日 TODO 清单并自动瘦身数据库。
   - **重要节点弹窗确认**：触发操作时弹出 macOS 原生对话框（`允许本次` / `允许并记住此类操作` / `拒绝`）；记住的常规低/中风险操作会随信任账本积累自动升级至 **L3 免打扰接管**，高风险动作（删除、破坏性命令、资金/凭据）永远强制弹窗。
7. **严格 Token 预算控制**
   - 每日默认估算上限 `25,000 tokens`（可在 `~/.shadowmind/config.json` 调整），超 80% 自动切换紧凑模式、超 90% 自动切入 `micro` 极简输出，优先本地 SQLite FTS5 与渐进式 Skill 索引加载。

---

## macOS 一行命令直装（推荐）

```bash
curl -fsSL https://zhifuxue.github.io/SHADOWMIND/install.sh | bash
```

安装脚本会自动完成：
- 安装核心引擎到 `~/.shadowmind/app`（覆盖升级时 **100% 保留已有记忆、TODO 与已学技能**）
- 自动编译 macOS 原生 Swift 桥接器到 `~/.shadowmind/bin/shadowmind-macbridge`
- 自动配置 **Antigravity**（`~/.gemini/config/`）、**JoyCode / JoyCoder**（`~/.joycode/` & `~/.joycoder/`）以及本机检测到的 Claude Code / Cursor / Codex
- 注册低功耗后台 `launchd` 守护进程（`com.zhifuxue.shadowmind.daemon`）

### 常用命令

```bash
shadowmind doctor            # 一键检查 macOS 权限、Swift 桥接、磁盘占用与 Token 预算
shadowmind status            # 查看当前存储、自主等级与待办统计
shadowmind morning --popup   # 立即生成今日晨间工作梳理并弹窗
shadowmind evening --popup   # 立即蒸馏今日记忆、梳理明日 TODO 并压缩数据库
shadowmind todo              # 查看未完成待办
shadowmind todo --add "排查预发超时" --prio P0 --due today
shadowmind autonomy L3       # 查看或切换 L0 / L1 / L2 / L3 自主接管等级
```

### JoyCode IDE 手动导入 MCP（如未自动识别）

打开 **JoyCode IDE → MCP 市场 → 全局配置文件 → `+ MCP配置`**，粘贴 `~/.shadowmind/harness-configs/joycode-mcp.json` 内容即可；同时可在 **JoyCode → 技能 (Skills)** 中导入 `~/.shadowmind/app/skills/shadowmind/SKILL.md`。

---

## 本地测试与验证

```bash
python3 -m unittest discover -s tests -v
```

## 卸载

```bash
bash ~/.shadowmind/app/scripts/uninstall.sh          # 卸载程序，保留记忆与技能
bash ~/.shadowmind/app/scripts/uninstall.sh --purge  # 彻底清空所有本地数据
```
