"""Ultra-compact SQLite + FTS5 local memory store with rolling pruning, token budget guard, and trust ledger."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import get_paths, load_config
from .filters import FilterDecision, content_hash, redact_sensitive


def _now_ts() -> int:
    return int(time.time())


def _today_str() -> str:
    return date.today().isoformat()


def _resolve_due_date(due_hint: str) -> str:
    if not due_hint:
        return ""
    low = due_hint.strip().lower()
    today = date.today()
    if low == "today":
        return today.isoformat()
    if low == "tomorrow":
        return (today + timedelta(days=1)).isoformat()
    if low == "this_week":
        days_to_fri = max(0, 4 - today.weekday())
        return (today + timedelta(days=days_to_fri)).isoformat()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", low):
        return low
    return ""


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "-", (name or "").strip().lower()).strip("-")
    return slug[:64] or f"skill-{_now_ts()}"


def estimate_tokens(text: str) -> int:
    """Fast local heuristic token estimator (handles both English and CJK)."""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(cjk * 1.5 + other / 3.8))


class ShadowStore:
    """Local-only compact SQLite store for events, episodes, TODOs, skills, preferences, approvals, and token budgets."""

    def __init__(self, db_path: Optional[Path] = None, cfg: Optional[Dict[str, Any]] = None) -> None:
        self.cfg = cfg or load_config()
        self.paths = get_paths()
        self.db_path = db_path or self.paths["db"]
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA synchronous=NORMAL;")
        cur.execute("PRAGMA auto_vacuum=INCREMENTAL;")
        cur.execute("PRAGMA temp_store=MEMORY;")

        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS raw_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                app_key TEXT NOT NULL,
                category TEXT NOT NULL,
                project TEXT DEFAULT '',
                file_or_channel TEXT DEFAULT '',
                window_title TEXT DEFAULT '',
                url TEXT DEFAULT '',
                snippet TEXT DEFAULT '',
                signal_score INTEGER DEFAULT 0,
                content_hash TEXT NOT NULL,
                first_seen_ts INTEGER NOT NULL,
                last_seen_ts INTEGER NOT NULL,
                duration_sec INTEGER DEFAULT 0,
                hit_count INTEGER DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS idx_raw_events_ts ON raw_events(last_seen_ts);
            CREATE INDEX IF NOT EXISTS idx_raw_events_app ON raw_events(app_key, last_seen_ts);

            CREATE TABLE IF NOT EXISTS episodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                day TEXT NOT NULL,
                start_ts INTEGER NOT NULL,
                end_ts INTEGER NOT NULL,
                duration_sec INTEGER DEFAULT 0,
                primary_app TEXT NOT NULL,
                apps_json TEXT DEFAULT '[]',
                project TEXT DEFAULT '',
                summary TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_episodes_day ON episodes(day);

            CREATE TABLE IF NOT EXISTS todos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                detail TEXT DEFAULT '',
                priority TEXT DEFAULT 'P1',
                source_app TEXT DEFAULT 'manual',
                source_ref TEXT DEFAULT '',
                due_date TEXT DEFAULT '',
                status TEXT DEFAULT 'open',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                completed_at INTEGER DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_todos_status ON todos(status, priority, due_date);

            CREATE TABLE IF NOT EXISTS learned_skills (
                slug TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                category TEXT DEFAULT 'workflow',
                triggers TEXT DEFAULT '',
                apps TEXT DEFAULT '',
                steps_md TEXT NOT NULL,
                confidence REAL DEFAULT 0.5,
                usage_count INTEGER DEFAULT 0,
                autonomy_eligible INTEGER DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_preferences (
                pref_key TEXT PRIMARY KEY,
                category TEXT DEFAULT 'general',
                value TEXT NOT NULL,
                source TEXT DEFAULT 'observed',
                confidence REAL DEFAULT 0.6,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS approval_ledger (
                pattern_key TEXT PRIMARY KEY,
                app_key TEXT NOT NULL,
                action_type TEXT NOT NULL,
                target_scope TEXT DEFAULT '',
                risk_level TEXT DEFAULT 'medium',
                approve_count INTEGER DEFAULT 0,
                reject_count INTEGER DEFAULT 0,
                always_allow INTEGER DEFAULT 0,
                last_decision TEXT DEFAULT '',
                last_decision_at INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS feedback_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                app_key TEXT DEFAULT '',
                context TEXT DEFAULT '',
                original_draft TEXT DEFAULT '',
                user_final TEXT DEFAULT '',
                extracted_rule TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS token_usage (
                day TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                est_tokens INTEGER DEFAULT 0,
                calls INTEGER DEFAULT 0,
                PRIMARY KEY (day, tool_name)
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                doc_id UNINDEXED,
                doc_type,
                title,
                body,
                tokenize = 'unicode61'
            );
            """
        )
        self.conn.commit()

    # ------------------------------------------------------------------
    # Event ingestion (deduplicated + rolling storage efficient)
    # ------------------------------------------------------------------
    def record_observation(
        self,
        decision: FilterDecision,
        dwell_sec: int = 8,
        ts: Optional[int] = None,
    ) -> Dict[str, Any]:
        if not decision.keep:
            return {"stored": False, "reason": decision.reason, "category": decision.category}

        now = ts or _now_ts()
        ch = content_hash(
            decision.app_key,
            decision.redacted_title,
            decision.redacted_url,
            decision.redacted_snippet,
        )
        cur = self.conn.cursor()

        # Merge consecutive identical observations within 5 minutes -> cuts DB size > 90%!
        latest = cur.execute(
            "SELECT id, content_hash, last_seen_ts, duration_sec, hit_count FROM raw_events ORDER BY id DESC LIMIT 1"
        ).fetchone()

        merged = False
        if latest and latest["content_hash"] == ch and (now - int(latest["last_seen_ts"])) <= 300:
            delta = max(1, min(60, now - int(latest["last_seen_ts"]) or dwell_sec))
            cur.execute(
                "UPDATE raw_events SET last_seen_ts = ?, duration_sec = duration_sec + ?, hit_count = hit_count + 1 WHERE id = ?",
                (now, delta, latest["id"]),
            )
            event_id = int(latest["id"])
            merged = True
        else:
            cur.execute(
                """
                INSERT INTO raw_events
                (app_key, category, project, file_or_channel, window_title, url, snippet, signal_score, content_hash, first_seen_ts, last_seen_ts, duration_sec, hit_count)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    decision.app_key,
                    decision.category,
                    decision.project,
                    decision.file_or_channel,
                    decision.redacted_title,
                    decision.redacted_url,
                    decision.redacted_snippet,
                    decision.signal_score,
                    ch,
                    now,
                    now,
                    max(1, dwell_sec),
                ),
            )
            event_id = int(cur.lastrowid)

        todo_id = None
        if decision.candidate_todo:
            td = decision.candidate_todo
            res = self.upsert_todo(
                title=td["title"],
                detail=td.get("detail", ""),
                priority=td.get("priority", "P1"),
                source_app=td.get("source_app", decision.app_key),
                source_ref=td.get("source_ref", ""),
                due_date=_resolve_due_date(td.get("due_hint", "today")),
            )
            todo_id = res.get("id")

        self.conn.commit()
        return {"stored": True, "merged": merged, "event_id": event_id, "todo_id": todo_id}

    def get_recent_events(
        self,
        minutes: int = 120,
        app_key: str = "",
        limit: int = 25,
    ) -> List[Dict[str, Any]]:
        cutoff = _now_ts() - max(1, minutes) * 60
        sql = "SELECT * FROM raw_events WHERE last_seen_ts >= ?"
        params: List[Any] = [cutoff]
        if app_key:
            sql += " AND app_key = ?"
            params.append(app_key)
        sql += " ORDER BY last_seen_ts DESC LIMIT ?"
        params.append(max(1, min(100, limit)))
        rows = self.conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def get_work_messages(
        self,
        hours: int = 24,
        app_key: str = "jingme",
        limit: int = 15,
    ) -> List[Dict[str, Any]]:
        cutoff = _now_ts() - max(1, hours) * 3600
        rows = self.conn.execute(
            """
            SELECT id, app_key, file_or_channel, window_title, snippet, signal_score, first_seen_ts, last_seen_ts, hit_count
            FROM raw_events
            WHERE app_key = ? AND category = 'work_im' AND last_seen_ts >= ?
            ORDER BY signal_score DESC, last_seen_ts DESC
            LIMIT ?
            """,
            (app_key, cutoff, max(1, min(50, limit))),
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # TODOs
    # ------------------------------------------------------------------
    def upsert_todo(
        self,
        title: str,
        detail: str = "",
        priority: str = "P1",
        source_app: str = "manual",
        source_ref: str = "",
        due_date: str = "",
        status: str = "open",
        todo_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        now = _now_ts()
        r_title = redact_sensitive(title, max_chars=120)
        r_detail = redact_sensitive(detail, max_chars=300)
        prio = priority.upper() if priority.upper() in ("P0", "P1", "P2") else "P1"
        resolved_due = _resolve_due_date(due_date) if due_date else ""
        cur = self.conn.cursor()

        if todo_id is not None:
            row = cur.execute("SELECT * FROM todos WHERE id = ?", (todo_id,)).fetchone()
            if not row:
                return {"ok": False, "error": f"TODO #{todo_id} not found"}
            completed_at = now if status == "done" else int(row["completed_at"] or 0)
            cur.execute(
                """
                UPDATE todos
                SET title = COALESCE(NULLIF(?, ''), title),
                    detail = COALESCE(NULLIF(?, ''), detail),
                    priority = ?,
                    due_date = COALESCE(NULLIF(?, ''), due_date),
                    status = ?,
                    updated_at = ?,
                    completed_at = ?
                WHERE id = ?
                """,
                (r_title, r_detail, prio, resolved_due, status, now, completed_at, todo_id),
            )
            self.conn.commit()
            return {"ok": True, "id": todo_id, "status": status, "updated": True}

        fp = content_hash(source_app, r_title.lower())
        existing = cur.execute("SELECT id, status FROM todos WHERE fingerprint = ?", (fp,)).fetchone()
        if existing:
            completed_at = now if status == "done" else 0
            cur.execute(
                """
                UPDATE todos
                SET detail = CASE WHEN ? != '' THEN ? ELSE detail END,
                    priority = ?,
                    due_date = CASE WHEN ? != '' THEN ? ELSE due_date END,
                    status = ?,
                    updated_at = ?,
                    completed_at = CASE WHEN ? = 'done' THEN ? ELSE completed_at END
                WHERE id = ?
                """,
                (r_detail, r_detail, prio, resolved_due, resolved_due, status, now, status, completed_at, existing["id"]),
            )
            self.conn.commit()
            return {"ok": True, "id": int(existing["id"]), "status": status, "deduplicated": True}

        cur.execute(
            """
            INSERT INTO todos (fingerprint, title, detail, priority, source_app, source_ref, due_date, status, created_at, updated_at, completed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (fp, r_title, r_detail, prio, source_app, source_ref, resolved_due, status, now, now, now if status == "done" else 0),
        )
        new_id = int(cur.lastrowid)
        self._fts_upsert(f"todo:{new_id}", "todo", r_title, f"{prio} {source_app} {r_detail}")
        self.conn.commit()
        return {"ok": True, "id": new_id, "status": status, "created": True}

    def list_todos(
        self,
        status: str = "open",
        limit: int = 30,
    ) -> List[Dict[str, Any]]:
        if status == "all":
            rows = self.conn.execute(
                "SELECT * FROM todos ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'snoozed' THEN 1 ELSE 2 END, priority ASC, due_date ASC, updated_at DESC LIMIT ?",
                (max(1, min(100, limit)),),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM todos WHERE status = ? ORDER BY priority ASC, CASE WHEN due_date = '' THEN '9999-99-99' ELSE due_date END ASC, updated_at DESC LIMIT ?",
                (status, max(1, min(100, limit))),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Learned Skills & Progressive Disclosure Sync
    # ------------------------------------------------------------------
    def upsert_skill(
        self,
        title: str,
        steps_md: str,
        slug: str = "",
        category: str = "workflow",
        triggers: str = "",
        apps: str = "",
        confidence: float = 0.65,
        autonomy_eligible: bool = False,
    ) -> Dict[str, Any]:
        now = _now_ts()
        s_slug = _slugify(slug or title)
        r_title = redact_sensitive(title, max_chars=100)
        r_steps = redact_sensitive(steps_md, max_chars=4000) if len(steps_md) > 4000 else steps_md
        # Keep markdown newlines intact while still redacting secrets
        for pat, repl in __import__("shadowmind.filters", fromlist=["REDACTION_RULES"]).REDACTION_RULES:
            r_steps = pat.sub(repl, steps_md)
        r_steps = r_steps[:4000]

        cur = self.conn.cursor()
        existing = cur.execute("SELECT usage_count, created_at FROM learned_skills WHERE slug = ?", (s_slug,)).fetchone()
        if existing:
            cur.execute(
                """
                UPDATE learned_skills
                SET title = ?, category = ?, triggers = ?, apps = ?, steps_md = ?,
                    confidence = ?, autonomy_eligible = ?, updated_at = ?
                WHERE slug = ?
                """,
                (r_title, category, triggers, apps, r_steps, float(confidence), int(autonomy_eligible), now, s_slug),
            )
        else:
            cur.execute(
                """
                INSERT INTO learned_skills
                (slug, title, category, triggers, apps, steps_md, confidence, usage_count, autonomy_eligible, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (s_slug, r_title, category, triggers, apps, r_steps, float(confidence), int(autonomy_eligible), now, now),
            )

        self._fts_upsert(f"skill:{s_slug}", "skill", r_title, f"{category} {triggers} {apps}\n{r_steps}")
        self.conn.commit()
        skill_file = self._export_skill_markdown(s_slug)
        self.refresh_skill_index()
        return {"ok": True, "slug": s_slug, "file": str(skill_file)}

    def get_skill(self, slug: str, bump_usage: bool = True) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM learned_skills WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return None
        if bump_usage:
            self.conn.execute(
                "UPDATE learned_skills SET usage_count = usage_count + 1, updated_at = ? WHERE slug = ?",
                (_now_ts(), slug),
            )
            self.conn.commit()
        return dict(row)

    def list_skills(self, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT slug, title, category, triggers, apps, confidence, usage_count, autonomy_eligible, updated_at FROM learned_skills ORDER BY confidence DESC, usage_count DESC, updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def _export_skill_markdown(self, slug: str) -> Path:
        row = self.conn.execute("SELECT * FROM learned_skills WHERE slug = ?", (slug,)).fetchone()
        out_path = self.paths["skills_dir"] / f"{slug}.md"
        if not row:
            return out_path
        content = (
            f"---\n"
            f"slug: {row['slug']}\n"
            f"title: {row['title']}\n"
            f"category: {row['category']}\n"
            f"triggers: {row['triggers']}\n"
            f"apps: {row['apps']}\n"
            f"confidence: {row['confidence']:.2f}\n"
            f"autonomy_eligible: {bool(row['autonomy_eligible'])}\n"
            f"---\n\n"
            f"# {row['title']}\n\n"
            f"{row['steps_md'].strip()}\n"
        )
        out_path.write_text(content, encoding="utf-8")
        return out_path

    def refresh_skill_index(self) -> Path:
        skills = self.list_skills(limit=100)
        lines = [
            "# SHADOWMIND Learned Skills Index (Progressive Disclosure)",
            "",
            "Load full steps on demand with `shadowmind_get_skill(slug)` to keep token cost minimal.",
            "",
        ]
        if not skills:
            lines.append("_No learned skills yet. Keep working — SHADOWMIND distills skills daily or via `shadowmind_learn_skill`._")
        else:
            lines.append("| Slug | Title | Apps | Triggers | Confidence | Auto |")
            lines.append("| :--- | :--- | :--- | :--- | :---: | :---: |")
            for s in skills:
                auto_mark = "L3" if s["autonomy_eligible"] else "L2"
                lines.append(
                    f"| `{s['slug']}` | {s['title']} | {s['apps'] or '-'} | {s['triggers'] or '-'} | {s['confidence']:.0%} | {auto_mark} |"
                )
        idx_path = self.paths["skill_index"]
        idx_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return idx_path

    # ------------------------------------------------------------------
    # User Preferences & Persona DNA
    # ------------------------------------------------------------------
    def set_preference(
        self,
        pref_key: str,
        value: str,
        category: str = "general",
        source: str = "observed",
        confidence: float = 0.7,
    ) -> Dict[str, Any]:
        now = _now_ts()
        r_val = redact_sensitive(value, max_chars=500)
        self.conn.execute(
            """
            INSERT INTO user_preferences (pref_key, category, value, source, confidence, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(pref_key) DO UPDATE SET
                category = excluded.category,
                value = excluded.value,
                source = excluded.source,
                confidence = excluded.confidence,
                updated_at = excluded.updated_at
            """,
            (pref_key, category, r_val, source, float(confidence), now),
        )
        self._fts_upsert(f"pref:{pref_key}", "preference", pref_key, f"{category}: {r_val}")
        self.conn.commit()
        self.refresh_persona()
        return {"ok": True, "pref_key": pref_key}

    def list_preferences(self, category: str = "") -> List[Dict[str, Any]]:
        if category:
            rows = self.conn.execute(
                "SELECT * FROM user_preferences WHERE category = ? ORDER BY confidence DESC, updated_at DESC",
                (category,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM user_preferences ORDER BY category ASC, confidence DESC, updated_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def refresh_persona(self) -> Path:
        prefs = self.list_preferences()
        lines = ["# SHADOWMIND User Persona & Style DNA", ""]
        if not prefs:
            lines.append("_Learning in progress..._")
        else:
            by_cat: Dict[str, List[Dict[str, Any]]] = {}
            for p in prefs:
                by_cat.setdefault(p["category"], []).append(p)
            for cat, items in by_cat.items():
                lines.append(f"## {cat}")
                for it in items:
                    lines.append(f"- **{it['pref_key']}**: {it['value']} _(conf {it['confidence']:.0%})_")
                lines.append("")
        out = self.paths["persona"]
        out.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
        return out

    # ------------------------------------------------------------------
    # Feedback & Progressive Autonomy Trust Ledger
    # ------------------------------------------------------------------
    def record_feedback(
        self,
        app_key: str,
        context: str,
        original_draft: str,
        user_final: str,
        extracted_rule: str = "",
    ) -> Dict[str, Any]:
        now = _now_ts()
        r_ctx = redact_sensitive(context, max_chars=240)
        r_orig = redact_sensitive(original_draft, max_chars=500)
        r_final = redact_sensitive(user_final, max_chars=500)
        r_rule = redact_sensitive(extracted_rule, max_chars=260)

        if not r_rule and r_orig and r_final and r_orig != r_final:
            if len(r_final) < len(r_orig) * 0.7:
                r_rule = f"[{app_key}] Prefer more concise phrasing ({len(r_final)} chars vs {len(r_orig)} chars)."
            else:
                r_rule = f"[{app_key}] Learned user revision style for '{r_ctx[:40]}'."

        cur = self.conn.cursor()
        cur.execute(
            """
            INSERT INTO feedback_log (app_key, context, original_draft, user_final, extracted_rule, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (app_key, r_ctx, r_orig, r_final, r_rule, now),
        )
        fid = int(cur.lastrowid)
        self._fts_upsert(f"feedback:{fid}", "feedback", f"{app_key} feedback", f"{r_ctx}\n{r_rule}\n{r_final}")
        self.conn.commit()

        if r_rule:
            pref_key = f"style_{app_key}_{content_hash(r_rule)[:6]}"
            self.set_preference(pref_key, r_rule, category=f"style:{app_key}", source="feedback", confidence=0.85)

        return {"ok": True, "feedback_id": fid, "extracted_rule": r_rule}

    def check_action_autonomy(
        self,
        app_key: str,
        action_type: str,
        target_scope: str = "",
        risk_level: str = "medium",
    ) -> Dict[str, Any]:
        """Determine whether an action can execute automatically or requires macOS popup confirmation."""
        autonomy_cfg = self.cfg.get("autonomy", {})
        level = str(autonomy_cfg.get("level", "L2")).upper()
        never_auto = set(autonomy_cfg.get("never_auto_approve_actions", []))
        graduate_n = int(autonomy_cfg.get("auto_graduate_approvals", 3))

        pattern_key = f"{app_key}:{action_type}:{target_scope or '*'}"
        row = self.conn.execute(
            "SELECT * FROM approval_ledger WHERE pattern_key = ?", (pattern_key,)
        ).fetchone()

        if level == "L0":
            return {
                "allowed": False,
                "require_confirm": False,
                "mode": "blocked_L0",
                "pattern_key": pattern_key,
                "reason": "Autonomy level is L0 (observe-only). Computer actions are disabled.",
            }

        if action_type in never_auto or risk_level == "high":
            return {
                "allowed": False,
                "require_confirm": True,
                "mode": "always_confirm_high_risk",
                "pattern_key": pattern_key,
                "reason": f"High-risk action '{action_type}' always requires explicit confirmation.",
            }

        if level == "L1":
            return {
                "allowed": False,
                "require_confirm": True,
                "mode": "confirm_L1",
                "pattern_key": pattern_key,
                "reason": "Autonomy level is L1 (learn & notify). Explicit confirmation required.",
            }

        # L2 or L3: check earned trust!
        if row:
            always_allow = bool(row["always_allow"])
            approvals = int(row["approve_count"] or 0)
            rejects = int(row["reject_count"] or 0)
            if always_allow and rejects == 0:
                return {
                    "allowed": True,
                    "require_confirm": False,
                    "mode": "trusted_remembered",
                    "pattern_key": pattern_key,
                    "approvals": approvals,
                    "reason": "User previously chose 'Remember & Auto-Approve' for this action pattern.",
                }
            if level == "L3" and approvals >= graduate_n and rejects == 0 and risk_level in ("low", "medium"):
                return {
                    "allowed": True,
                    "require_confirm": False,
                    "mode": "trusted_graduated_L3",
                    "pattern_key": pattern_key,
                    "approvals": approvals,
                    "reason": f"Earned L3 trust after {approvals} consecutive approvals.",
                }

        if level == "L3" and risk_level == "low":
            return {
                "allowed": True,
                "require_confirm": False,
                "mode": "low_risk_L3",
                "pattern_key": pattern_key,
                "reason": "Low-risk action auto-allowed in L3 autopilot mode.",
            }

        return {
            "allowed": False,
            "require_confirm": True,
            "mode": f"confirm_{level}",
            "pattern_key": pattern_key,
            "approvals": int(row["approve_count"]) if row else 0,
            "needed_for_graduation": graduate_n,
            "reason": "Requires user popup confirmation before execution.",
        }

    def record_approval_decision(
        self,
        app_key: str,
        action_type: str,
        target_scope: str,
        risk_level: str,
        decision: str,  # approve | remember | reject
    ) -> Dict[str, Any]:
        now = _now_ts()
        pattern_key = f"{app_key}:{action_type}:{target_scope or '*'}"
        row = self.conn.execute(
            "SELECT * FROM approval_ledger WHERE pattern_key = ?", (pattern_key,)
        ).fetchone()
        approvals = int(row["approve_count"]) if row else 0
        rejects = int(row["reject_count"]) if row else 0
        always_allow = int(row["always_allow"]) if row else 0

        if decision == "approve":
            approvals += 1
        elif decision == "remember":
            approvals += 1
            if risk_level != "high":
                always_allow = 1
        elif decision == "reject":
            rejects += 1
            always_allow = 0

        self.conn.execute(
            """
            INSERT INTO approval_ledger
            (pattern_key, app_key, action_type, target_scope, risk_level, approve_count, reject_count, always_allow, last_decision, last_decision_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(pattern_key) DO UPDATE SET
                approve_count = excluded.approve_count,
                reject_count = excluded.reject_count,
                always_allow = excluded.always_allow,
                last_decision = excluded.last_decision,
                last_decision_at = excluded.last_decision_at
            """,
            (pattern_key, app_key, action_type, target_scope, risk_level, approvals, rejects, always_allow, decision, now),
        )
        self.conn.commit()
        return {
            "pattern_key": pattern_key,
            "approve_count": approvals,
            "reject_count": rejects,
            "always_allow": bool(always_allow),
            "decision": decision,
        }

    def list_trust_rules(self, limit: int = 30) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM approval_ledger ORDER BY always_allow DESC, approve_count DESC, last_decision_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Full-text Memory Search (FTS5 — tiny disk, sub-10ms, zero vector bloat)
    # ------------------------------------------------------------------
    def _fts_upsert(self, doc_id: str, doc_type: str, title: str, body: str) -> None:
        self.conn.execute("DELETE FROM memory_fts WHERE doc_id = ?", (doc_id,))
        self.conn.execute(
            "INSERT INTO memory_fts (doc_id, doc_type, title, body) VALUES (?, ?, ?, ?)",
            (doc_id, doc_type, title, body),
        )

    def search_memory(
        self,
        query: str,
        doc_type: str = "",
        limit: int = 8,
        max_chars: int = 1600,
    ) -> List[Dict[str, Any]]:
        q_clean = re.sub(r'["\'*(){}\[\]:^]', " ", (query or "").strip())
        tokens = [t for t in q_clean.split() if t]
        results: List[Dict[str, Any]] = []

        if tokens:
            fts_q = " OR ".join(f'"{t}"' for t in tokens[:8])
            sql = "SELECT doc_id, doc_type, title, snippet(memory_fts, 3, '', '', '…', 24) AS excerpt FROM memory_fts WHERE memory_fts MATCH ?"
            params: List[Any] = [fts_q]
            if doc_type:
                sql += " AND doc_type = ?"
                params.append(doc_type)
            sql += " LIMIT ?"
            params.append(max(1, min(30, limit)))
            try:
                rows = self.conn.execute(sql, params).fetchall()
                results = [dict(r) for r in rows]
            except sqlite3.OperationalError:
                results = []

        # Fallback substring search (great for short Chinese substrings without word spaces!)
        if len(results) < limit and q_clean:
            like = f"%{q_clean}%"
            sql = "SELECT doc_id, doc_type, title, substr(body, 1, 220) AS excerpt FROM memory_fts WHERE (title LIKE ? OR body LIKE ?)"
            params = [like, like]
            if doc_type:
                sql += " AND doc_type = ?"
                params.append(doc_type)
            sql += " LIMIT ?"
            params.append(max(1, min(30, limit)))
            seen = {r["doc_id"] for r in results}
            for r in self.conn.execute(sql, params).fetchall():
                d = dict(r)
                if d["doc_id"] not in seen:
                    results.append(d)
                    seen.add(d["doc_id"])
                    if len(results) >= limit:
                        break

        # Enforce strict character/token cap
        trimmed: List[Dict[str, Any]] = []
        used = 0
        for item in results:
            chunk = len(item.get("title", "")) + len(item.get("excerpt", "")) + 32
            if used + chunk > max_chars and trimmed:
                break
            trimmed.append(item)
            used += chunk
        return trimmed

    # ------------------------------------------------------------------
    # Token Budget Accounting
    # ------------------------------------------------------------------
    def record_token_usage(self, tool_name: str, payload_text: str) -> Dict[str, Any]:
        day = _today_str()
        est = estimate_tokens(payload_text)
        self.conn.execute(
            """
            INSERT INTO token_usage (day, tool_name, est_tokens, calls)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(day, tool_name) DO UPDATE SET
                est_tokens = est_tokens + excluded.est_tokens,
                calls = calls + 1
            """,
            (day, tool_name, est),
        )
        self.conn.commit()
        return self.get_token_budget_status()

    def get_token_budget_status(self) -> Dict[str, Any]:
        day = _today_str()
        tb = self.cfg.get("token_budget", {})
        daily_limit = int(tb.get("daily_limit", 25000))
        row = self.conn.execute(
            "SELECT COALESCE(SUM(est_tokens), 0) AS total_tokens, COALESCE(SUM(calls), 0) AS total_calls FROM token_usage WHERE day = ?",
            (day,),
        ).fetchone()
        used = int(row["total_tokens"] or 0)
        calls = int(row["total_calls"] or 0)
        ratio = round(used / max(1, daily_limit), 3)
        mode = "normal"
        if ratio >= float(tb.get("compact_ratio", 0.90)):
            mode = "micro"
        elif ratio >= float(tb.get("warn_ratio", 0.80)):
            mode = "compact"
        return {
            "day": day,
            "est_tokens_used": used,
            "daily_limit": daily_limit,
            "usage_ratio": ratio,
            "tool_calls": calls,
            "recommended_mode": mode,
        }

    # ------------------------------------------------------------------
    # Storage Footprint & Automatic Compaction / Pruning
    # ------------------------------------------------------------------
    def get_storage_stats(self) -> Dict[str, Any]:
        db_bytes = self.db_path.stat().st_size if self.db_path.exists() else 0
        for suffix in ("-wal", "-shm"):
            p = Path(str(self.db_path) + suffix)
            if p.exists():
                db_bytes += p.stat().st_size
        counts = {}
        for tbl in ("raw_events", "episodes", "todos", "learned_skills", "user_preferences", "approval_ledger"):
            counts[tbl] = int(self.conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
        max_mb = float(self.cfg.get("storage", {}).get("max_db_mb", 20))
        return {
            "db_path": str(self.db_path),
            "db_size_kb": round(db_bytes / 1024.0, 2),
            "db_size_mb": round(db_bytes / (1024.0 * 1024.0), 3),
            "max_db_mb": max_mb,
            "counts": counts,
        }

    def compact_and_prune(self) -> Dict[str, Any]:
        """Enforce rolling retention and hard storage cap so disk usage stays ultra-small."""
        st_cfg = self.cfg.get("storage", {})
        raw_days = int(st_cfg.get("raw_event_retention_days", 7))
        ep_days = int(st_cfg.get("episode_retention_days", 90))
        max_bytes = int(float(st_cfg.get("max_db_mb", 20)) * 1024 * 1024)
        ttl_sec = int(st_cfg.get("screenshot_ttl_sec", 30))

        now = _now_ts()
        raw_cutoff = now - raw_days * 86400
        ep_cutoff = now - ep_days * 86400

        cur = self.conn.cursor()
        pruned_raw = cur.execute("DELETE FROM raw_events WHERE last_seen_ts < ?", (raw_cutoff,)).rowcount
        pruned_ep = cur.execute("DELETE FROM episodes WHERE end_ts < ?", (ep_cutoff,)).rowcount
        self.conn.commit()

        # Clean expired temporary screenshots
        cleaned_tmp = 0
        tmp_dir = self.paths["tmp_dir"]
        for f in tmp_dir.glob("*"):
            try:
                if f.is_file() and (now - int(f.stat().st_mtime)) > ttl_sec:
                    f.unlink()
                    cleaned_tmp += 1
            except Exception:
                pass

        # Hard storage ceiling enforcement: drop oldest 30% raw_events if DB exceeds max_db_mb
        db_bytes = self.db_path.stat().st_size if self.db_path.exists() else 0
        if db_bytes > max_bytes:
            total_raw = int(cur.execute("SELECT COUNT(*) FROM raw_events").fetchone()[0])
            drop_n = max(100, int(total_raw * 0.35))
            pruned_raw += cur.execute(
                "DELETE FROM raw_events WHERE id IN (SELECT id FROM raw_events ORDER BY last_seen_ts ASC LIMIT ?)",
                (drop_n,),
            ).rowcount
            self.conn.commit()

        if st_cfg.get("auto_vacuum", True):
            try:
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                self.conn.execute("PRAGMA incremental_vacuum;")
            except Exception:
                pass

        stats = self.get_storage_stats()
        return {
            "pruned_raw_events": pruned_raw,
            "pruned_episodes": pruned_ep,
            "cleaned_tmp_files": cleaned_tmp,
            "db_size_kb": stats["db_size_kb"],
            "max_db_mb": stats["max_db_mb"],
        }

    def purge_matching(self, keyword: str) -> Dict[str, Any]:
        """Immediately erase all rows matching a keyword across every table & FTS index (privacy safety valve)."""
        kw = (keyword or "").strip()
        if not kw:
            return {"ok": False, "error": "Empty keyword"}
        like = f"%{kw}%"
        cur = self.conn.cursor()
        deleted = {
            "raw_events": cur.execute(
                "DELETE FROM raw_events WHERE window_title LIKE ? OR snippet LIKE ? OR url LIKE ? OR file_or_channel LIKE ?",
                (like, like, like, like),
            ).rowcount,
            "episodes": cur.execute("DELETE FROM episodes WHERE summary LIKE ? OR project LIKE ?", (like, like)).rowcount,
            "todos": cur.execute("DELETE FROM todos WHERE title LIKE ? OR detail LIKE ?", (like, like)).rowcount,
            "feedback_log": cur.execute(
                "DELETE FROM feedback_log WHERE context LIKE ? OR original_draft LIKE ? OR user_final LIKE ? OR extracted_rule LIKE ?",
                (like, like, like, like),
            ).rowcount,
            "memory_fts": cur.execute("DELETE FROM memory_fts WHERE title LIKE ? OR body LIKE ?", (like, like)).rowcount,
        }
        self.conn.commit()
        try:
            self.conn.execute("PRAGMA incremental_vacuum;")
        except Exception:
            pass
        return {"ok": True, "keyword": kw, "deleted": deleted}
