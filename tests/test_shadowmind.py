"""Comprehensive test suite for SHADOWMIND:
- Strict fail-closed privacy & chitchat filtering (zero persistence of WeChat, JingMe chitchat, personal privacy)
- Secret / PII redaction (API keys, Bearer tokens, phone numbers, ID cards)
- Compact SQLite storage, consecutive deduplication, rolling retention pruning & keyword purge
- Zero-token workflow pattern mining, fast feedback delta learning, skill compilation & progressive disclosure
- Morning briefing & evening wrap-up + TODO lifecycle
- L0 -> L1 -> L2 -> L3 progressive autonomy & trust graduation
- Dual-check (version + buildTimestamp) auto-updater & proactive macOS upgrade popup logic
- End-to-end MCP JSON-RPC 2.0 stdio server (both newline-delimited & Content-Length framing) across all 20 tools
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shadowmind.config import load_config, save_config
from shadowmind.filters import classify_observation, filter_im_lines, redact_sensitive
from shadowmind.learning import distill_day, generate_evening_briefing, generate_morning_briefing, mine_workflow_patterns
from shadowmind.macos_bridge import get_ui_snapshot
from shadowmind.mcp_server import TOOLS, ShadowMindMCP
from shadowmind.storage import ShadowStore
from shadowmind.updater import check_for_update, is_newer_build, maybe_prompt_update


class ShadowMindTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.old_home = os.environ.get("SHADOWMIND_HOME")
        self.old_mock = os.environ.get("SHADOWMIND_MOCK_MACOS")
        os.environ["SHADOWMIND_HOME"] = self.tmp.name
        os.environ["SHADOWMIND_MOCK_MACOS"] = "1"
        os.environ["SHADOWMIND_MOCK_CONFIRM"] = "approve"
        self.cfg = load_config()
        self.store = ShadowStore(cfg=self.cfg)

    def tearDown(self) -> None:
        self.store.close()
        if self.old_home is None:
            os.environ.pop("SHADOWMIND_HOME", None)
        else:
            os.environ["SHADOWMIND_HOME"] = self.old_home
        if self.old_mock is None:
            os.environ.pop("SHADOWMIND_MOCK_MACOS", None)
        else:
            os.environ["SHADOWMIND_MOCK_MACOS"] = self.old_mock
        os.environ.pop("SHADOWMIND_MOCK_UPDATE_CHOICE", None)
        self.tmp.cleanup()

    # 1. Strict Privacy & Zero-Chitchat Persistence
    def test_strict_fail_closed_privacy_and_chitchat_filters(self) -> None:
        # WeChat must ALWAYS be blocked
        d_wc = classify_observation("WeChat", "项目交流群", snippet="线上报错紧急修复", bundle_id="com.tencent.xinWeChat", cfg=self.cfg)
        self.assertFalse(d_wc.keep)
        self.assertEqual(d_wc.category, "ignored_app")

        # JingMe casual group must be blocked
        d_jm_grp = classify_observation("京Me", "研发干饭拼单群", snippet="今天中午吃什么外卖？", cfg=self.cfg)
        self.assertFalse(d_jm_grp.keep)
        self.assertEqual(d_jm_grp.category, "ignored_chitchat")

        # JingMe ambiguous personal/everyday chat with NO work signal -> FAIL-CLOSED REJECT!
        d_jm_ambig = classify_observation("京Me", "张三", snippet="下周三有空的话我们去公园逛一逛聊聊近况呀", cfg=self.cfg)
        self.assertFalse(d_jm_ambig.keep)

        # JingMe private family/health/financial topic -> ALWAYS BLOCKED even if a work keyword appears!
        d_jm_priv = classify_observation("京Me", "李四", snippet="明天请假陪爸妈去医院体检，顺便确认一下房贷转账", cfg=self.cfg)
        self.assertFalse(d_jm_priv.keep)
        self.assertEqual(d_jm_priv.category, "ignored_privacy")

        # JingMe mixed multi-line chat -> scrubs chitchat bubble, keeps ONLY verified work bubble!
        d_jm_mixed = classify_observation(
            "京Me",
            "订单核心研发群",
            snippet="中午点奶茶吗哈哈 | 周末带家人去看电影 | @我 麻烦看下预发订单接口 Timeout 报错 ORD-8812",
            cfg=self.cfg,
        )
        self.assertTrue(d_jm_mixed.keep)
        self.assertNotIn("奶茶", d_jm_mixed.redacted_snippet)
        self.assertNotIn("家人", d_jm_mixed.redacted_snippet)
        self.assertIn("ORD-8812", d_jm_mixed.redacted_snippet)
        self.assertIsNotNone(d_jm_mixed.candidate_todo)

        # Live UI snapshot refuses WeChat & scrubs JingMe chitchat bubbles
        wc_snap = get_ui_snapshot("微信")
        self.assertFalse(wc_snap["ok"])
        self.assertTrue(wc_snap.get("blocked_privacy"))

        jm_snap = get_ui_snapshot("JingMe")
        self.assertTrue(jm_snap["ok"])
        all_labels = " ".join(n["label"] for n in jm_snap["nodes"])
        self.assertNotIn("奶茶", all_labels)
        self.assertIn("ORD-992", all_labels)

        # Chrome entertainment & incognito blocked; JD/GitHub work tabs kept
        self.assertFalse(classify_observation("Google Chrome", "搞笑视频", url="https://www.bilibili.com/video/BV123", cfg=self.cfg).keep)
        self.assertFalse(classify_observation("Google Chrome", "Incognito - Search", url="https://github.com/org/repo", cfg=self.cfg).keep)
        self.assertTrue(classify_observation("Google Chrome", "PR #42 Fix order lock", url="https://coding.jd.com/order/pr/42", cfg=self.cfg).keep)

        # Nothing blocked should ever enter SQLite!
        for bad in (d_wc, d_jm_grp, d_jm_ambig, d_jm_priv):
            r = self.store.record_observation(bad)
            self.assertFalse(r["stored"])
        self.assertEqual(self.store.get_storage_stats()["counts"]["raw_events"], 0)

    def test_secret_and_pii_redaction(self) -> None:
        raw = "Bearer eyJhbGciOiJIUzI1NiJ9.abc sk-1234567890abcdefghij 手机13812345678 身份证110101199001011234 password=mySecret99"
        red = redact_sensitive(raw)
        self.assertNotIn("eyJhbGci", red)
        self.assertNotIn("sk-1234567890", red)
        self.assertNotIn("13812345678", red)
        self.assertNotIn("110101199001011234", red)
        self.assertNotIn("mySecret99", red)
        self.assertIn("[REDACTED_PHONE]", red)
        self.assertIn("[REDACTED_ID]", red)

    # 2. Compact Storage, Deduplication, Pruning & Privacy Purge
    def test_storage_dedup_pruning_and_purge(self) -> None:
        now = int(time.time())
        d = classify_observation("IntelliJ IDEA", "order-service – OrderService.java", cfg=self.cfg)
        r1 = self.store.record_observation(d, dwell_sec=8, ts=now)
        r2 = self.store.record_observation(d, dwell_sec=8, ts=now + 10)
        self.assertTrue(r1["stored"])
        self.assertTrue(r2["merged"])
        self.assertEqual(self.store.get_storage_stats()["counts"]["raw_events"], 1)

        # Insert an expired 10-day-old raw event and verify pruning removes it
        old_ts = now - 10 * 86400
        d_old = classify_observation("JoyCode", "legacy-repo – OldJob.java", cfg=self.cfg)
        self.store.record_observation(d_old, dwell_sec=10, ts=old_ts)
        self.assertEqual(self.store.get_storage_stats()["counts"]["raw_events"], 2)
        comp = self.store.compact_and_prune()
        self.assertEqual(comp["pruned_raw_events"], 1)
        self.assertEqual(self.store.get_storage_stats()["counts"]["raw_events"], 1)

        # Instant keyword purge
        purged = self.store.purge_matching("OrderService")
        self.assertTrue(purged["ok"])
        self.assertEqual(purged["deleted"]["raw_events"], 1)

    # 3. Learning, Pattern Mining, Feedback Delta & Briefings
    def test_pattern_mining_skill_learning_and_briefings(self) -> None:
        now = int(time.time()) - 600
        # Simulate 3 repetitions of: jingme -> chrome -> intellij -> joycode
        seq = [
            ("京Me", "订单核心群", "", "@我 预发环境订单接口报错 ORD-101 麻烦排查"),
            ("Google Chrome", "Grafana - Order Latency", "https://grafana.internal/d/order", ""),
            ("IntelliJ IDEA", "order-service – OrderLock.java", "", ""),
            ("JoyCode", "order-service – Fix lock timeout", "", ""),
        ]
        t = now
        for rep in range(3):
            for app, title, url, snip in seq:
                dec = classify_observation(app, title, url=url, snippet=f"{snip} #{rep}" if snip else "", cfg=self.cfg)
                self.assertTrue(dec.keep)
                self.store.record_observation(dec, dwell_sec=20, ts=t)
                t += 15
            t += 60

        patterns = mine_workflow_patterns(self.store, days=7, min_support=3)
        self.assertTrue(len(patterns) >= 1)

        # Evening wrap-up distills episodes, promotes skill, compacts storage
        ev = generate_evening_briefing(self.store)
        self.assertEqual(ev["kind"], "evening")
        self.assertTrue(Path(ev["file"]).exists())
        self.assertTrue(len(self.store.list_skills()) >= 1)

        # Fast feedback learning
        fb = self.store.record_feedback(
            app_key="jingme",
            context="回复线上告警排查进度",
            original_draft="好的收到，我马上去看这个线上告警的问题，稍后同步给您",
            user_final="已定位是锁超时，10分钟内提PR修复",
            extracted_rule="京Me回复告警直接给根因+预计修复时间，不废话",
        )
        self.assertTrue(fb["ok"])
        hits = self.store.search_memory("锁超时")
        self.assertTrue(len(hits) >= 1)

        # Morning briefing
        mo = generate_morning_briefing(self.store)
        self.assertEqual(mo["kind"], "morning")
        self.assertTrue(mo["open_todo_count"] >= 1)
        self.assertIn("ORD-101", mo["markdown"])

    # 4. L0 -> L3 Progressive Autonomy Graduation
    def test_progressive_autonomy_graduation(self) -> None:
        # In L2 default, jingme_send requires popup confirmation initially
        p0 = self.store.check_action_autonomy("jingme", "jingme_send", "订单核心群", "medium")
        self.assertFalse(p0["allowed"])
        self.assertTrue(p0["require_confirm"])

        # User clicks "允许并记住此类操作" -> immediately earns trust!
        self.store.record_approval_decision("jingme", "jingme_send", "订单核心群", "medium", "remember")
        p1 = self.store.check_action_autonomy("jingme", "jingme_send", "订单核心群", "medium")
        self.assertTrue(p1["allowed"])
        self.assertEqual(p1["mode"], "trusted_remembered")

        # High-risk action NEVER auto-approves even if remembered
        self.store.record_approval_decision("system", "delete_file", "/tmp/x", "high", "remember")
        p_hi = self.store.check_action_autonomy("system", "delete_file", "/tmp/x", "high")
        self.assertFalse(p_hi["allowed"])
        self.assertTrue(p_hi["require_confirm"])

        # L3 auto-graduation after 3 clean approvals
        self.cfg["autonomy"]["level"] = "L3"
        save_config(self.cfg)
        self.store.cfg = self.cfg
        for _ in range(3):
            self.store.record_approval_decision("intellij", "mac_hotkey", "cmd+f9", "medium", "approve")
        p_l3 = self.store.check_action_autonomy("intellij", "mac_hotkey", "cmd+f9", "medium")
        self.assertTrue(p_l3["allowed"])
        self.assertEqual(p_l3["mode"], "trusted_graduated_L3")

    # 5. Dual-Check Auto-Updater & Proactive Popup
    def test_updater_dual_check_and_proactive_popup(self) -> None:
        self.assertTrue(is_newer_build({"version": "1.0.0", "buildTimestamp": 100}, {"version": "1.0.1", "buildTimestamp": 100}))
        self.assertTrue(is_newer_build({"version": "1.0.0", "buildTimestamp": 100}, {"version": "1.0.0", "buildTimestamp": 200}))
        self.assertFalse(is_newer_build({"version": "1.0.0", "buildTimestamp": 200}, {"version": "1.0.0", "buildTimestamp": 200}))

        fake_remote = {
            "version": "1.1.0",
            "buildTimestamp": int(time.time()) + 100,
            "commit": "abc1234",
            "notes": "新增京Me智能模板",
        }
        info = check_for_update(remote_override=fake_remote)
        self.assertTrue(info["update_available"])

        # Simulate proactive popup where user clicks "upgrade"
        os.environ["SHADOWMIND_MOCK_UPDATE_CHOICE"] = "upgrade"
        res = maybe_prompt_update(force_popup=True, remote_override=fake_remote)
        self.assertEqual(res["user_decision"], "upgrade")
        self.assertTrue(res["upgrade_result"]["ok"])

        # Simulate "ignore" -> subsequent non-forced check respects ignore state
        fake_remote2 = {**fake_remote, "version": "1.2.0"}
        os.environ["SHADOWMIND_MOCK_UPDATE_CHOICE"] = "ignore"
        res2 = maybe_prompt_update(force_popup=True, remote_override=fake_remote2)
        self.assertEqual(res2["user_decision"], "ignore")
        # Reset last_check_ts to test ignore skip
        st_path = Path(self.tmp.name) / "updater_state.json"
        st = json.loads(st_path.read_text(encoding="utf-8"))
        st["last_check_ts"] = 0
        st_path.write_text(json.dumps(st), encoding="utf-8")
        res3 = maybe_prompt_update(force_popup=False, remote_override=fake_remote2)
        self.assertEqual(res3.get("popup_skipped"), "ignored_by_user")

    # 6. End-to-End MCP JSON-RPC 2.0 Stdio Protocol (Newline + Content-Length)
    def test_mcp_stdio_dual_framing_and_tools(self) -> None:
        self.assertEqual(len(TOOLS), 20)
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT)

        # A) Newline-delimited JSON-RPC (Antigravity / JoyCode / Claude Code)
        requests_nd = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "shadowmind_status", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "shadowmind_todo_upsert", "arguments": {"title": "完成发版验证", "priority": "P0", "due_date": "today"}}}),
                json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "mac_ui_snapshot", "arguments": {"app_name": "微信"}}}),
                json.dumps({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "mac_draft_or_send_jingme", "arguments": {"target_chat": "订单核心群", "message": "已修复，预发验证通过", "send_now": False}}}),
            ]
        ) + "\n"

        proc = subprocess.run(
            [sys.executable, "-m", "shadowmind.mcp_server"],
            input=requests_nd,
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
        self.assertEqual(len(lines), 6)  # notification yields no response
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "SHADOWMIND")
        self.assertEqual(len(lines[1]["result"]["tools"]), 20)
        # WeChat snapshot MUST return error/privacy block
        self.assertTrue(lines[4]["result"]["isError"])
        # JingMe draft succeeded with confirmation
        jm_res = json.loads(lines[5]["result"]["content"][0]["text"])
        self.assertTrue(jm_res["ok"])

        # B) Content-Length framed JSON-RPC (LSP-style MCP hosts)
        payload = json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"}).encode("utf-8")
        framed_in = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload
        proc2 = subprocess.run(
            [sys.executable, "-m", "shadowmind.mcp_server"],
            input=framed_in,
            capture_output=True,
            env=env,
            timeout=10,
        )
        self.assertEqual(proc2.returncode, 0)
        self.assertTrue(proc2.stdout.startswith(b"Content-Length:"))
        self.assertIn(b'"id":99', proc2.stdout)


if __name__ == "__main__":
    unittest.main()
