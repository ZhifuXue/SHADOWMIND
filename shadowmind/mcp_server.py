"""Universal zero-dependency MCP Server (JSON-RPC 2.0 over stdio) for Antigravity, JoyCode, Claude Code, Cursor & Codex.

Supports both newline-delimited JSON-RPC and Content-Length framed JSON-RPC automatically,
enforces daily token budgets, and gates all macOS computer-use actions via the L0-L3 trust ledger.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List, Optional, Tuple

from . import __app_name__, __version__
from .config import load_config, save_config
from .filters import classify_observation, redact_sensitive
from .learning import distill_day, generate_evening_briefing, generate_morning_briefing
from .macos_bridge import (
    capture_screenshot_b64,
    click,
    click_by_label,
    focus_app,
    get_frontmost_context,
    get_ui_snapshot,
    open_url,
    press_hotkey,
    scroll,
    send_jingme_webhook,
    show_confirm_dialog,
    show_notification,
    type_text,
)
from .storage import ShadowStore

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "shadowmind_status",
        "description": "Get compact SHADOWMIND health: local SQLite disk usage (KB/MB), autonomy level (L0-L3), daily token budget status, and learned skill/TODO counts.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "shadowmind_get_context",
        "description": "Get ultra-compact (~150 tokens) current macOS desktop context (frontmost app, IntelliJ project/file, Chrome work URL, JoyCode/Antigravity session, recent work timeline). Automatically skips WeChat and casual chitchat.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_recent_minutes": {"type": "integer", "default": 45, "description": "Minutes of recent filtered work timeline to include (default 45)."},
                "mode": {"type": "string", "enum": ["micro", "compact", "full"], "default": "compact"},
            },
        },
    },
    {
        "name": "shadowmind_search_memory",
        "description": "Search local SQLite FTS5 memory (learned skills, work episodes, user style preferences, feedback rules, TODOs) with strict token budgeting.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Keywords, project name, colleague/channel name, or error phrase."},
                "doc_type": {"type": "string", "enum": ["", "skill", "episode", "preference", "feedback", "todo"], "default": ""},
                "limit": {"type": "integer", "default": 6},
            },
            "required": ["query"],
        },
    },
    {
        "name": "shadowmind_get_skill",
        "description": "Progressive-disclosure skill loader. Pass empty slug to list the lightweight index of learned user skills, or pass a slug to load its full procedure.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "slug": {"type": "string", "default": "", "description": "Skill slug to load, or empty to list index."},
            },
        },
    },
    {
        "name": "shadowmind_learn_skill",
        "description": "Persist or refine a reusable procedural skill learned from the user's real workflow (across JingMe, IntelliJ, JoyCode, Chrome, Antigravity) so any AI harness masters it permanently.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "steps_md": {"type": "string", "description": "Concise markdown procedure: trigger, exact steps, verification, edge cases."},
                "slug": {"type": "string", "default": ""},
                "category": {"type": "string", "default": "workflow"},
                "triggers": {"type": "string", "default": ""},
                "apps": {"type": "string", "default": ""},
                "confidence": {"type": "number", "default": 0.75},
                "autonomy_eligible": {"type": "boolean", "default": False},
            },
            "required": ["title", "steps_md"],
        },
    },
    {
        "name": "shadowmind_record_feedback",
        "description": "Fast-learn from a user edit, correction, or preference rule (e.g., how they edited a JingMe reply draft or preferred a coding pattern). Immediately updates persona & future behavior.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "app_key": {"type": "string", "default": "jingme"},
                "context": {"type": "string"},
                "original_draft": {"type": "string", "default": ""},
                "user_final": {"type": "string", "default": ""},
                "extracted_rule": {"type": "string", "default": ""},
            },
            "required": ["context"],
        },
    },
    {
        "name": "shadowmind_todo_list",
        "description": "List tracked daily TODOs (auto-extracted from JingMe/IntelliJ/Chrome/JoyCode/Antigravity or manually added), sorted by priority and due date.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["open", "done", "snoozed", "all"], "default": "open"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "shadowmind_todo_upsert",
        "description": "Add, update, complete, or snooze a TODO item.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "todo_id": {"type": "integer", "description": "Existing TODO ID to update/complete; omit to create or dedup-update."},
                "title": {"type": "string", "default": ""},
                "detail": {"type": "string", "default": ""},
                "priority": {"type": "string", "enum": ["P0", "P1", "P2"], "default": "P1"},
                "source_app": {"type": "string", "default": "manual"},
                "due_date": {"type": "string", "default": "", "description": "YYYY-MM-DD or today/tomorrow/this_week"},
                "status": {"type": "string", "enum": ["open", "done", "snoozed"], "default": "open"},
            },
        },
    },
    {
        "name": "shadowmind_daily_briefing",
        "description": "Generate Morning Work Plan ('morning'), Evening Wrap-up + Tomorrow TODOs + Distillation ('evening'), compact storage ('compact'), or check for updates with native macOS upgrade popup ('check_update').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["morning", "evening", "distill", "compact", "check_update"], "default": "morning"},
                "popup": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "shadowmind_check_messages",
        "description": "Fetch recent high-signal WORK messages captured from JingMe (WeChat and casual chitchat are already stripped locally), ranked by urgency.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "hours": {"type": "integer", "default": 24},
                "limit": {"type": "integer", "default": 10},
            },
        },
    },
    {
        "name": "shadowmind_request_confirmation",
        "description": "Show a native macOS popup dialog at an important node for user confirmation ('允许本次' / '允许并记住此类操作' / '拒绝') and record trust graduation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "message": {"type": "string"},
                "app_key": {"type": "string", "default": "system"},
                "action_type": {"type": "string", "default": "confirm_node"},
                "target_scope": {"type": "string", "default": ""},
                "risk_level": {"type": "string", "enum": ["low", "medium", "high"], "default": "medium"},
                "allow_remember": {"type": "boolean", "default": True},
            },
            "required": ["title", "message"],
        },
    },
    {
        "name": "shadowmind_autonomy_policy",
        "description": "Inspect or update SHADOWMIND progressive autonomy level (L0 observe-only, L1 learn+notify, L2 draft+popup confirm, L3 trusted-whitelist autopilot) and inspect earned trust rules.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "set_level": {"type": "string", "enum": ["", "L0", "L1", "L2", "L3"], "default": ""},
                "revoke_pattern": {"type": "string", "default": "", "description": "Optional pattern_key to revoke auto-approval."},
            },
        },
    },
    {
        "name": "mac_ui_snapshot",
        "description": "Inspect structured macOS Accessibility UI elements (roles, labels, clickable bounds) of the frontmost or named app. Strongly preferred over screenshots to save tokens!",
        "inputSchema": {
            "type": "object",
            "properties": {
                "app_name": {"type": "string", "default": "", "description": "Target app (e.g., JingMe, IntelliJ IDEA, Google Chrome, JoyCode); empty = frontmost."},
                "max_nodes": {"type": "integer", "default": 50},
            },
        },
    },
    {
        "name": "mac_screenshot",
        "description": "Capture an on-demand compressed JPEG screenshot (auto-deleted from disk immediately). Use ONLY when mac_ui_snapshot lacks visual detail to avoid burning tokens.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_width": {"type": "integer", "default": 1200},
                "quality": {"type": "integer", "default": 60},
            },
        },
    },
    {
        "name": "mac_focus_app",
        "description": "Focus/activate a macOS application (e.g., JingMe, IntelliJ IDEA, JoyCode, Google Chrome) or open an http/https URL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "app_name": {"type": "string", "default": ""},
                "url": {"type": "string", "default": ""},
            },
        },
    },
    {
        "name": "mac_click",
        "description": "Click a macOS UI element by Accessibility label_query OR screen coordinates (x, y). Protected by SHADOWMIND L0-L3 autonomy & confirmation popup.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "label_query": {"type": "string", "default": "", "description": "Preferred: Accessibility label text to locate & click."},
                "app_name": {"type": "string", "default": ""},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "right": {"type": "boolean", "default": False},
                "double": {"type": "boolean", "default": False},
                "reason": {"type": "string", "default": "UI interaction"},
                "risk_level": {"type": "string", "enum": ["low", "medium", "high"], "default": "low"},
            },
        },
    },
    {
        "name": "mac_type_text",
        "description": "Type Unicode/Chinese text into the focused macOS input field (clipboard-safe Cmd+V paste). Protected by SHADOWMIND autonomy & confirmation popup.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "app_name": {"type": "string", "default": ""},
                "press_enter": {"type": "boolean", "default": False},
                "reason": {"type": "string", "default": "Type text"},
                "risk_level": {"type": "string", "enum": ["low", "medium", "high"], "default": "medium"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "mac_hotkey",
        "description": "Send a macOS keyboard shortcut (e.g., 'cmd+k', 'cmd+shift+p', 'enter'). Dangerous quit/shutdown combos are hard-blocked.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "keys": {"type": "string"},
                "app_name": {"type": "string", "default": ""},
                "reason": {"type": "string", "default": "Trigger shortcut"},
                "risk_level": {"type": "string", "enum": ["low", "medium", "high"], "default": "low"},
            },
            "required": ["keys"],
        },
    },
    {
        "name": "mac_scroll",
        "description": "Scroll the current macOS window (negative dy scrolls down, positive dy scrolls up).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dy": {"type": "integer", "default": -5},
                "dx": {"type": "integer", "default": 0},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
            },
        },
    },
    {
        "name": "mac_draft_or_send_jingme",
        "description": "Safe end-to-end work reply helper for JingMe (京Me): drafts a reply into the active/target work thread (or sends via configured official Webhook). Always pops up macOS confirmation unless the target channel earned L3 trust.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_chat": {"type": "string", "description": "Target work colleague or work group name in JingMe."},
                "message": {"type": "string", "description": "Drafted concise work reply."},
                "send_now": {"type": "boolean", "default": False, "description": "False = paste draft only; True = send after confirmation/L3 trust."},
                "use_webhook": {"type": "boolean", "default": False, "description": "Send via configured official JingMe webhook if available."},
            },
            "required": ["target_chat", "message"],
        },
    },
]


class ShadowMindMCP:
    def __init__(self, store: Optional[ShadowStore] = None) -> None:
        self.cfg = load_config()
        self.store = store or ShadowStore(cfg=self.cfg)

    def _guard_action(
        self,
        app_key: str,
        action_type: str,
        target_scope: str,
        risk_level: str,
        popup_title: str,
        popup_msg: str,
    ) -> Tuple[bool, Dict[str, Any]]:
        policy = self.store.check_action_autonomy(app_key, action_type, target_scope, risk_level)
        if policy.get("allowed"):
            return True, {"autonomy_mode": policy["mode"], "confirmed_automatically": True}
        if not policy.get("require_confirm"):
            return False, {"ok": False, "blocked": True, "reason": policy.get("reason", "Blocked by autonomy policy")}

        timeout = int(self.cfg.get("autonomy", {}).get("confirm_timeout_sec", 90))
        allow_rem = risk_level != "high"
        dlg = show_confirm_dialog(popup_title, popup_msg, allow_remember=allow_rem, timeout_sec=timeout)
        dec = dlg.get("decision", "reject")
        ledger = self.store.record_approval_decision(app_key, action_type, target_scope, risk_level, dec)
        if dec in ("approve", "remember"):
            return True, {"autonomy_mode": f"user_{dec}", "trust_ledger": ledger}
        return False, {"ok": False, "cancelled_by_user": True, "decision": dec, "trust_ledger": ledger}

    def _cap_payload(self, tool_name: str, data: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        tb_status = self.store.get_token_budget_status()
        tb_cfg = self.cfg.get("token_budget", {})
        max_chars = (
            int(tb_cfg.get("micro_max_chars", 650))
            if tb_status["recommended_mode"] == "micro"
            else int(tb_cfg.get("default_max_chars", 1800))
        )
        # Allow slightly larger payload for briefings & explicit skill bodies
        if tool_name in ("shadowmind_daily_briefing", "shadowmind_get_skill", "mac_ui_snapshot"):
            max_chars = max(max_chars, 3200)

        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        if len(raw) > max_chars and tool_name != "mac_screenshot":
            # Gracefully truncate verbose fields while preserving valid JSON
            compact = {
                "truncated_for_token_budget": True,
                "token_budget_mode": tb_status["recommended_mode"],
                "preview": raw[: max_chars - 120] + "…",
            }
            raw = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
        updated_budget = self.store.record_token_usage(tool_name, raw if tool_name != "mac_screenshot" else "screenshot")
        return raw, updated_budget

    def call_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        self.cfg = load_config()
        self.store.cfg = self.cfg
        args = args or {}

        if name == "shadowmind_status":
            return {
                "ok": True,
                "version": __version__,
                "autonomy_level": self.cfg.get("autonomy", {}).get("level", "L2"),
                "storage": self.store.get_storage_stats(),
                "token_budget": self.store.get_token_budget_status(),
                "schedule": self.cfg.get("schedule", {}),
            }

        if name == "shadowmind_get_context":
            mode = args.get("mode", "compact")
            mins = int(args.get("include_recent_minutes", 45))
            live = get_frontmost_context(capture_snippet=(mode != "micro"), max_snippet_chars=260)
            # Filter live context so WeChat/privacy never leaks to LLM!
            if live.get("ok"):
                dec = classify_observation(
                    app_name=live.get("app", ""),
                    window_title=live.get("title", ""),
                    url=live.get("url", ""),
                    snippet=live.get("snippet", ""),
                    bundle_id=live.get("bundle_id", ""),
                    cfg=self.cfg,
                )
                if not dec.keep:
                    live_summary = {"app": "filtered", "reason": dec.reason}
                else:
                    live_summary = {
                        "app": dec.app_key,
                        "category": dec.category,
                        "project": dec.project,
                        "focus": dec.file_or_channel or dec.redacted_title,
                        "url": dec.redacted_url,
                        "snippet": "" if mode == "micro" else dec.redacted_snippet,
                    }
            else:
                live_summary = {"error": live.get("error", "unavailable")}

            recent_limit = 4 if mode == "micro" else (8 if mode == "compact" else 15)
            recent = [
                {
                    "app": r["app_key"],
                    "focus": r["file_or_channel"] or r["window_title"],
                    "proj": r["project"],
                    "dur_s": r["duration_sec"],
                }
                for r in self.store.get_recent_events(minutes=mins, limit=recent_limit)
            ]
            open_todos = len(self.store.list_todos(status="open", limit=50))
            return {
                "ok": True,
                "live": live_summary,
                "recent_work": recent,
                "open_todos": open_todos,
                "autonomy": self.cfg.get("autonomy", {}).get("level", "L2"),
            }

        if name == "shadowmind_search_memory":
            tb_mode = self.store.get_token_budget_status()["recommended_mode"]
            cap = 600 if tb_mode == "micro" else 1500
            hits = self.store.search_memory(
                query=str(args.get("query", "")),
                doc_type=str(args.get("doc_type", "")),
                limit=int(args.get("limit", 6)),
                max_chars=cap,
            )
            return {"ok": True, "count": len(hits), "hits": hits}

        if name == "shadowmind_get_skill":
            slug = str(args.get("slug", "")).strip()
            if not slug:
                skills = self.store.list_skills(limit=30)
                return {
                    "ok": True,
                    "count": len(skills),
                    "skills": [
                        {"slug": s["slug"], "title": s["title"], "apps": s["apps"], "conf": s["confidence"], "auto": bool(s["autonomy_eligible"])}
                        for s in skills
                    ],
                }
            sk = self.store.get_skill(slug, bump_usage=True)
            if not sk:
                return {"ok": False, "error": f"Skill '{slug}' not found."}
            return {"ok": True, "skill": sk}

        if name == "shadowmind_learn_skill":
            return self.store.upsert_skill(
                title=str(args["title"]),
                steps_md=str(args["steps_md"]),
                slug=str(args.get("slug", "")),
                category=str(args.get("category", "workflow")),
                triggers=str(args.get("triggers", "")),
                apps=str(args.get("apps", "")),
                confidence=float(args.get("confidence", 0.75)),
                autonomy_eligible=bool(args.get("autonomy_eligible", False)),
            )

        if name == "shadowmind_record_feedback":
            return self.store.record_feedback(
                app_key=str(args.get("app_key", "jingme")),
                context=str(args.get("context", "")),
                original_draft=str(args.get("original_draft", "")),
                user_final=str(args.get("user_final", "")),
                extracted_rule=str(args.get("extracted_rule", "")),
            )

        if name == "shadowmind_todo_list":
            todos = self.store.list_todos(status=str(args.get("status", "open")), limit=int(args.get("limit", 20)))
            return {
                "ok": True,
                "count": len(todos),
                "todos": [
                    {
                        "id": t["id"],
                        "prio": t["priority"],
                        "title": t["title"],
                        "src": t["source_app"],
                        "due": t["due_date"],
                        "status": t["status"],
                    }
                    for t in todos
                ],
            }

        if name == "shadowmind_todo_upsert":
            return self.store.upsert_todo(
                todo_id=args.get("todo_id"),
                title=str(args.get("title", "")),
                detail=str(args.get("detail", "")),
                priority=str(args.get("priority", "P1")),
                source_app=str(args.get("source_app", "manual")),
                due_date=str(args.get("due_date", "")),
                status=str(args.get("status", "open")),
            )

        if name == "shadowmind_daily_briefing":
            kind = str(args.get("kind", "morning"))
            popup = bool(args.get("popup", False))
            if kind == "morning":
                res = generate_morning_briefing(self.store)
                if popup:
                    show_confirm_dialog("晨间工作梳理", res["popup_summary"], allow_remember=False, timeout_sec=45)
                return {"ok": True, "kind": "morning", "file": res["file"], "markdown": res["markdown"]}
            if kind == "evening":
                res = generate_evening_briefing(self.store)
                if popup:
                    show_confirm_dialog("晚间复盘 & 明日 TODO", res["popup_summary"], allow_remember=False, timeout_sec=45)
                return {"ok": True, "kind": "evening", "file": res["file"], "markdown": res["markdown"]}
            if kind == "distill":
                return {"ok": True, "distill": distill_day(self.store)}
            if kind == "check_update":
                from .updater import check_for_update, maybe_prompt_update

                return maybe_prompt_update(force_popup=popup) if popup else check_for_update()
            return {"ok": True, "compaction": self.store.compact_and_prune()}

        if name == "shadowmind_check_messages":
            msgs = self.store.get_work_messages(hours=int(args.get("hours", 24)), app_key="jingme", limit=int(args.get("limit", 10)))
            return {
                "ok": True,
                "channel": "jingme",
                "chitchat_and_wechat_filtered": True,
                "count": len(msgs),
                "messages": [
                    {
                        "chat": m["file_or_channel"] or m["window_title"],
                        "snippet": m["snippet"],
                        "score": m["signal_score"],
                        "ts": m["last_seen_ts"],
                    }
                    for m in msgs
                ],
            }

        if name == "shadowmind_request_confirmation":
            dlg = show_confirm_dialog(
                title=str(args["title"]),
                message=str(args["message"]),
                allow_remember=bool(args.get("allow_remember", True)),
                timeout_sec=int(self.cfg.get("autonomy", {}).get("confirm_timeout_sec", 90)),
            )
            dec = dlg.get("decision", "reject")
            ledger = self.store.record_approval_decision(
                app_key=str(args.get("app_key", "system")),
                action_type=str(args.get("action_type", "confirm_node")),
                target_scope=str(args.get("target_scope", "")),
                risk_level=str(args.get("risk_level", "medium")),
                decision=dec,
            )
            return {"ok": True, "decision": dec, "approved": dec in ("approve", "remember"), "trust_ledger": ledger}

        if name == "shadowmind_autonomy_policy":
            set_level = str(args.get("set_level", "")).upper().strip()
            revoke = str(args.get("revoke_pattern", "")).strip()
            if set_level in ("L0", "L1", "L2", "L3"):
                # Upgrading to L3 requires explicit confirmation popup!
                if set_level == "L3" and self.cfg.get("autonomy", {}).get("level") != "L3":
                    dlg = show_confirm_dialog(
                        "升级至 L3 渐进接管模式",
                        "允许 SHADOWMIND 对你曾选择「记住并自动执行」的低/中风险工作流自动接管执行？（高风险删除/外部未授权消息仍强制弹窗确认）",
                        allow_remember=False,
                        timeout_sec=60,
                    )
                    if dlg.get("decision") not in ("approve", "remember"):
                        return {"ok": False, "cancelled": True, "level": self.cfg["autonomy"]["level"]}
                self.cfg["autonomy"]["level"] = set_level
                save_config(self.cfg)
            if revoke:
                self.store.conn.execute("UPDATE approval_ledger SET always_allow = 0 WHERE pattern_key = ?", (revoke,))
                self.store.conn.commit()
            return {
                "ok": True,
                "level": self.cfg["autonomy"]["level"],
                "auto_graduate_approvals": self.cfg["autonomy"]["auto_graduate_approvals"],
                "trust_rules": self.store.list_trust_rules(limit=20),
            }

        # ---------------- macOS Computer-Use Tools ----------------
        if name == "mac_ui_snapshot":
            return get_ui_snapshot(app_name=str(args.get("app_name", "")), max_nodes=int(args.get("max_nodes", 50)))

        if name == "mac_screenshot":
            return capture_screenshot_b64(max_width=int(args.get("max_width", 1200)), quality=int(args.get("quality", 60)))

        if name == "mac_focus_app":
            url = str(args.get("url", "")).strip()
            if url:
                return open_url(url)
            app_name = str(args.get("app_name", "")).strip()
            if not app_name:
                return {"ok": False, "error": "Provide app_name or url."}
            return focus_app(app_name)

        if name == "mac_click":
            app_name = str(args.get("app_name", ""))
            label_q = str(args.get("label_query", "")).strip()
            risk = str(args.get("risk_level", "low"))
            scope = label_q or f"{args.get('x')},{args.get('y')}"
            ok, meta = self._guard_action(
                app_key=app_name or "macos",
                action_type="mac_click",
                target_scope=scope,
                risk_level=risk,
                popup_title="确认桌面点击操作",
                popup_msg=f"应用: {app_name or '当前窗口'}\n目标: {scope}\n原因: {args.get('reason', 'UI 点击')}",
            )
            if not ok:
                return meta
            if label_q:
                res = click_by_label(label_q, app_name=app_name, double=bool(args.get("double", False)))
            else:
                if args.get("x") is None or args.get("y") is None:
                    return {"ok": False, "error": "Provide label_query or both x and y."}
                res = click(int(args["x"]), int(args["y"]), right=bool(args.get("right", False)), double=bool(args.get("double", False)))
            res.update(meta)
            return res

        if name == "mac_type_text":
            text = str(args.get("text", ""))
            app_name = str(args.get("app_name", ""))
            press_enter = bool(args.get("press_enter", False))
            risk = str(args.get("risk_level", "medium"))
            ok, meta = self._guard_action(
                app_key=app_name or "macos",
                action_type="mac_type_text",
                target_scope=f"{app_name or 'focused'}:enter={press_enter}",
                risk_level=risk,
                popup_title="确认桌面输入内容",
                popup_msg=f"应用: {app_name or '当前焦点输入框'}\n内容预览: {redact_sensitive(text, 160)}\n自动回车发送: {'是' if press_enter else '否'}\n原因: {args.get('reason', '')}",
            )
            if not ok:
                return meta
            if app_name:
                focus_app(app_name)
            res = type_text(text, press_enter=press_enter)
            res.update(meta)
            return res

        if name == "mac_hotkey":
            keys = str(args.get("keys", ""))
            app_name = str(args.get("app_name", ""))
            risk = str(args.get("risk_level", "low"))
            ok, meta = self._guard_action(
                app_key=app_name or "macos",
                action_type="mac_hotkey",
                target_scope=keys.lower(),
                risk_level=risk,
                popup_title="确认快捷键操作",
                popup_msg=f"应用: {app_name or '当前窗口'}\n快捷键: {keys}\n原因: {args.get('reason', '')}",
            )
            if not ok:
                return meta
            if app_name:
                focus_app(app_name)
            res = press_hotkey(keys)
            res.update(meta)
            return res

        if name == "mac_scroll":
            return scroll(
                dy=int(args.get("dy", -5)),
                dx=int(args.get("dx", 0)),
                x=args.get("x"),
                y=args.get("y"),
            )

        if name == "mac_draft_or_send_jingme":
            chat = str(args["target_chat"]).strip()
            msg = str(args["message"]).strip()
            send_now = bool(args.get("send_now", False))
            use_wh = bool(args.get("use_webhook", False))
            action_type = "jingme_send" if send_now else "jingme_draft"
            risk = "medium" if send_now else "low"

            ok, meta = self._guard_action(
                app_key="jingme",
                action_type=action_type,
                target_scope=chat,
                risk_level=risk,
                popup_title=f"京Me {'发送' if send_now else '填入草稿'}确认",
                popup_msg=f"对象: {chat}\n动作: {'直接发送工作消息' if send_now else '仅填入输入框草稿（不发送）'}\n\n消息内容:\n{redact_sensitive(msg, 320)}",
            )
            if not ok:
                return meta

            if use_wh:
                wh = self.cfg.get("jingme", {}).get("webhook_url", "")
                res = send_jingme_webhook(msg, wh)
                res.update(meta)
                return res

            focus_app("京Me")
            # Try focusing JingMe input box via Accessibility label or current focus
            click_by_label("输入", app_name="京Me")
            res = type_text(msg, press_enter=send_now)
            res["target_chat"] = chat
            res["sent"] = send_now and bool(res.get("ok"))
            res.update(meta)
            if send_now and res.get("ok"):
                show_notification("SHADOWMIND · 京Me 已发送", chat, msg[:100])
            return res

        return {"ok": False, "error": f"Unknown tool: {name}"}

    def handle_request(self, req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        method = req.get("method", "")
        req_id = req.get("id")
        params = req.get("params") or {}

        # Notifications have no id -> no response required
        if req_id is None and method.startswith("notifications/"):
            return None

        if method == "initialize":
            client_proto = params.get("protocolVersion") or "2024-11-05"
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": client_proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": __app_name__, "version": __version__},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

        if method == "tools/call":
            t_name = str(params.get("name", ""))
            t_args = params.get("arguments") or {}
            try:
                result_obj = self.call_tool(t_name, t_args)
                if t_name == "mac_screenshot" and result_obj.get("ok") and result_obj.get("base64"):
                    b64 = result_obj.pop("base64")
                    mime = result_obj.get("mime_type", "image/jpeg")
                    meta_txt, _ = self._cap_payload(t_name, result_obj)
                    content: List[Dict[str, Any]] = [
                        {"type": "image", "data": b64, "mimeType": mime},
                        {"type": "text", "text": meta_txt},
                    ]
                else:
                    text, _ = self._cap_payload(t_name, result_obj)
                    content = [{"type": "text", "text": text}]
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": content, "isError": not bool(result_obj.get("ok", True))},
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)}],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def _read_message(stream: Any) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Read either a Content-Length framed message or a newline-delimited JSON-RPC message.

    Returns (parsed_dict_or_none, used_content_length_framing).
    """
    while True:
        line = stream.readline()
        if not line:
            return None, False
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            # Drain remaining headers until blank line
            while True:
                hdr = stream.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stream.read(length)
            if not body:
                return None, True
            return json.loads(body.decode("utf-8")), True
        return json.loads(stripped.decode("utf-8")), False


def _write_message(stream: Any, payload: Dict[str, Any], framed: bool) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framed:
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def main() -> int:
    server = ShadowMindMCP()
    in_buf = sys.stdin.buffer
    out_buf = sys.stdout.buffer
    try:
        while True:
            try:
                msg, framed = _read_message(in_buf)
            except Exception as exc:
                _write_message(
                    out_buf,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
                    framed=False,
                )
                continue
            if msg is None:
                break
            resp = server.handle_request(msg)
            if resp is not None:
                _write_message(out_buf, resp, framed=framed)
    finally:
        server.store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
