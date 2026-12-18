"""Zero-token local pattern mining, daily memory distillation, and morning/evening briefings."""

from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import get_paths
from .storage import ShadowStore


def _day_bounds(day_str: str) -> Tuple[int, int]:
    dt = datetime.strptime(day_str, "%Y-%m-%d")
    start = int(dt.timestamp())
    end = int((dt + timedelta(days=1)).timestamp()) - 1
    return start, end


def mine_workflow_patterns(store: ShadowStore, days: int = 7, min_support: int = 2) -> List[Dict[str, Any]]:
    """Mine repeated cross-app workflow sequences strictly locally (zero LLM tokens!)."""
    cutoff = int(time.time()) - days * 86400
    rows = store.conn.execute(
        "SELECT app_key, project, file_or_channel, last_seen_ts FROM raw_events WHERE last_seen_ts >= ? ORDER BY first_seen_ts ASC",
        (cutoff,),
    ).fetchall()

    # Collapse consecutive same-app events into transition sequences within 20-min windows
    sessions: List[List[str]] = []
    cur_seq: List[str] = []
    prev_ts = 0
    for r in rows:
        ts = int(r["last_seen_ts"])
        app = r["app_key"]
        if prev_ts and (ts - prev_ts) > 1200:
            if len(cur_seq) >= 2:
                sessions.append(cur_seq)
            cur_seq = []
        if not cur_seq or cur_seq[-1] != app:
            cur_seq.append(app)
        prev_ts = ts
    if len(cur_seq) >= 2:
        sessions.append(cur_seq)

    # Count 3-step and 2-step work sequences
    ngram_counts: Counter[Tuple[str, ...]] = Counter()
    for seq in sessions:
        for n in (3, 2):
            for i in range(len(seq) - n + 1):
                gram = tuple(seq[i : i + n])
                if len(set(gram)) >= 2:
                    ngram_counts[gram] += 1

    patterns: List[Dict[str, Any]] = []
    for gram, cnt in ngram_counts.most_common(10):
        if cnt < min_support:
            continue
        chain = " -> ".join(gram)
        patterns.append(
            {
                "chain": chain,
                "apps": list(gram),
                "count": cnt,
                "suggested_slug": "workflow-" + "-".join(gram),
            }
        )
    return patterns[:5]


def distill_day(store: ShadowStore, day_str: Optional[str] = None) -> Dict[str, Any]:
    """Compress raw events for a day into compact episodes, mine workflow skills, and prune storage."""
    target_day = day_str or date.today().isoformat()
    start_ts, end_ts = _day_bounds(target_day)
    rows = store.conn.execute(
        "SELECT * FROM raw_events WHERE last_seen_ts BETWEEN ? AND ? ORDER BY first_seen_ts ASC",
        (start_ts, end_ts),
    ).fetchall()

    app_seconds: Dict[str, int] = defaultdict(int)
    proj_seconds: Dict[str, int] = defaultdict(int)
    work_channels: Counter[str] = Counter()

    # Group into 30-min work episodes
    episodes_created = 0
    buckets: List[List[Dict[str, Any]]] = []
    cur_bucket: List[Dict[str, Any]] = []
    bucket_start = 0

    for r in rows:
        d = dict(r)
        dur = max(1, int(d["duration_sec"] or 8))
        app_seconds[d["app_key"]] += dur
        if d["project"]:
            proj_seconds[d["project"]] += dur
        if d["app_key"] == "jingme" and d["file_or_channel"]:
            work_channels[d["file_or_channel"]] += 1

        ts = int(d["last_seen_ts"])
        if not cur_bucket:
            bucket_start = ts
            cur_bucket.append(d)
        elif (ts - bucket_start) <= 1800:
            cur_bucket.append(d)
        else:
            buckets.append(cur_bucket)
            cur_bucket = [d]
            bucket_start = ts
    if cur_bucket:
        buckets.append(cur_bucket)

    # Replace today's episodes cleanly so re-running distill is idempotent
    store.conn.execute("DELETE FROM episodes WHERE day = ?", (target_day,))
    now = int(time.time())
    for b in buckets:
        apps = Counter(x["app_key"] for x in b)
        primary_app = apps.most_common(1)[0][0]
        projs = [x["project"] for x in b if x["project"]]
        top_proj = Counter(projs).most_common(1)[0][0] if projs else ""
        titles = []
        for x in b:
            t = x["file_or_channel"] or x["window_title"]
            if t and t not in titles:
                titles.append(t[:60])
            if len(titles) >= 3:
                break
        dur = sum(max(1, int(x["duration_sec"] or 8)) for x in b)
        summary = f"[{primary_app}] {top_proj or 'workspace'} ({dur // 60}m): " + " | ".join(titles)
        cur = store.conn.execute(
            """
            INSERT INTO episodes (day, start_ts, end_ts, duration_sec, primary_app, apps_json, project, summary, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                target_day,
                int(b[0]["first_seen_ts"]),
                int(b[-1]["last_seen_ts"]),
                dur,
                primary_app,
                json.dumps(list(apps.keys())),
                top_proj,
                summary,
                now,
            ),
        )
        ep_id = int(cur.lastrowid)
        store._fts_upsert(f"ep:{ep_id}", "episode", f"{target_day} {primary_app} {top_proj}", summary)
        episodes_created += 1

    store.conn.commit()

    # Mine recurring multi-app workflows & promote confident ones into learned skills
    patterns = mine_workflow_patterns(store, days=7, min_support=3)
    promoted_skills: List[str] = []
    for pat in patterns:
        existing = store.get_skill(pat["suggested_slug"], bump_usage=False)
        if not existing:
            steps = (
                f"Detected recurring cross-app workflow ({pat['count']}x in 7 days): `{pat['chain']}`.\n\n"
                f"1. Gather minimal context from `{pat['apps'][0]}` using `shadowmind_get_context` or `mac_ui_snapshot`.\n"
                f"2. Cross-reference memory with `shadowmind_search_memory` before asking user.\n"
                f"3. Transition cleanly across `{' -> '.join(pat['apps'])}` to resolve the work item.\n"
                f"4. Record any user edit via `shadowmind_record_feedback` to sharpen this SOP.\n"
            )
            store.upsert_skill(
                slug=pat["suggested_slug"],
                title=f"Auto-learned SOP: {pat['chain']}",
                category="auto_workflow",
                triggers=", ".join(pat["apps"]),
                apps=", ".join(pat["apps"]),
                steps_md=steps,
                confidence=min(0.85, 0.45 + 0.08 * pat["count"]),
                autonomy_eligible=False,
            )
            promoted_skills.append(pat["suggested_slug"])

    # Update top focus apps/projects in persona
    if app_seconds:
        top_apps = ", ".join(f"{k}({v // 60}m)" for k, v in sorted(app_seconds.items(), key=lambda x: -x[1])[:5])
        store.set_preference("active_work_apps", top_apps, category="work_rhythm", source="distilled", confidence=0.8)
    if proj_seconds:
        top_projs = ", ".join(k for k, _ in sorted(proj_seconds.items(), key=lambda x: -x[1])[:5])
        store.set_preference("active_projects", top_projs, category="work_rhythm", source="distilled", confidence=0.8)

    compaction = store.compact_and_prune()
    return {
        "day": target_day,
        "episodes_created": episodes_created,
        "focus_minutes_by_app": {k: round(v / 60.0, 1) for k, v in sorted(app_seconds.items(), key=lambda x: -x[1])},
        "top_projects": [k for k, _ in sorted(proj_seconds.items(), key=lambda x: -x[1])[:5]],
        "top_jingme_work_threads": [k for k, _ in work_channels.most_common(5)],
        "patterns_found": patterns,
        "promoted_skills": promoted_skills,
        "compaction": compaction,
    }


def generate_morning_briefing(store: ShadowStore, day_str: Optional[str] = None) -> Dict[str, Any]:
    """Generate concise morning work plan (早上梳理今天要干什么)."""
    today = day_str or date.today().isoformat()
    yesterday = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=1)).date().isoformat()

    open_todos = store.list_todos(status="open", limit=20)
    overdue = [t for t in open_todos if t["due_date"] and t["due_date"] < today]
    due_today = [t for t in open_todos if t["due_date"] == today]
    other_open = [t for t in open_todos if t not in overdue and t not in due_today]

    recent_im = store.get_work_messages(hours=18, app_key="jingme", limit=5)
    y_eps = store.conn.execute(
        "SELECT summary FROM episodes WHERE day = ? ORDER BY end_ts DESC LIMIT 4", (yesterday,)
    ).fetchall()
    skills = store.list_skills(limit=5)

    lines = [f"# 🌅 SHADOWMIND 晨间工作梳理 · {today}", ""]

    lines.append("## 1. 今日高优待办 (TODO)")
    if overdue:
        lines.append("### ⚠️ 逾期未完")
        for t in overdue[:5]:
            lines.append(f"- [#{t['id']}] **{t['priority']}** {t['title']} _(原截止 {t['due_date']})_")
    if due_today:
        lines.append("### 🎯 今日到期")
        for t in due_today[:6]:
            lines.append(f"- [#{t['id']}] **{t['priority']}** {t['title']} _(来源: {t['source_app']})_")
    if other_open:
        lines.append("### 📌 持续推进")
        for t in other_open[:5]:
            due_lbl = f" · 截止 {t['due_date']}" if t["due_date"] else ""
            lines.append(f"- [#{t['id']}] **{t['priority']}** {t['title']}{due_lbl}")
    if not open_todos:
        lines.append("- 当前无未完成待办，可以专注推进核心开发任务。")

    lines.append("")
    lines.append("## 2. 京Me 近 18 小时工作消息（已自动过滤闲聊/微信）")
    if recent_im:
        for m in recent_im:
            lines.append(f"- **{m['file_or_channel'] or m['window_title']}**: {(m['snippet'] or '')[:90]}")
    else:
        lines.append("- 暂无需要处理的新工作消息。")

    lines.append("")
    lines.append("## 3. 昨日未完上下文续接")
    if y_eps:
        for r in y_eps:
            lines.append(f"- {r['summary']}")
    else:
        lines.append("- 暂无昨日记录（后台观察器启动后会自动沉淀）。")

    if skills:
        lines.append("")
        lines.append(f"## 4. 已掌握技能 ({len(skills)} 项活跃)")
        lines.append("- " + " · ".join(f"`{s['slug']}` ({s['confidence']:.0%})" for s in skills))

    markdown = "\n".join(lines).strip() + "\n"
    out_path = get_paths()["briefings_dir"] / f"{today}-morning.md"
    out_path.write_text(markdown, encoding="utf-8")

    # Ultra-short summary for macOS native popup notification
    top_items = [t["title"] for t in (overdue + due_today + other_open)[:3]]
    popup_text = (
        f"今日待办 {len(open_todos)} 项（逾期 {len(overdue)} / 今日 {len(due_today)}），"
        f"京Me 工作消息 {len(recent_im)} 条。\n"
        + ("\n".join(f"• {x}" for x in top_items) if top_items else "• 暂无紧急待办，祝工作高效！")
    )
    return {
        "kind": "morning",
        "day": today,
        "file": str(out_path),
        "open_todo_count": len(open_todos),
        "overdue_count": len(overdue),
        "work_message_count": len(recent_im),
        "popup_summary": popup_text,
        "markdown": markdown,
    }


def generate_evening_briefing(store: ShadowStore, day_str: Optional[str] = None) -> Dict[str, Any]:
    """Distill today's work, summarize completed/remaining TODOs, and prepare tomorrow's list (晚上梳理总结与明日 TODO)."""
    today = day_str or date.today().isoformat()
    tomorrow = (datetime.strptime(today, "%Y-%m-%d") + timedelta(days=1)).date().isoformat()

    distill = distill_day(store, today)
    start_ts, end_ts = _day_bounds(today)

    done_today = store.conn.execute(
        "SELECT id, title, priority FROM todos WHERE status = 'done' AND completed_at BETWEEN ? AND ? ORDER BY completed_at DESC",
        (start_ts, end_ts),
    ).fetchall()
    open_todos = store.list_todos(status="open", limit=15)
    token_stat = store.get_token_budget_status()
    storage_stat = store.get_storage_stats()

    lines = [f"# 🌙 SHADOWMIND 晚间复盘与明日 TODO · {today}", ""]

    lines.append("## 1. 今日专注投入分布")
    if distill["focus_minutes_by_app"]:
        for app, mins in distill["focus_minutes_by_app"].items():
            lines.append(f"- **{app}**: {mins} 分钟")
    else:
        lines.append("- 今日暂无采集到的专注记录。")

    if distill["top_projects"]:
        lines.append(f"- 活跃工程/站点: {', '.join(distill['top_projects'])}")

    lines.append("")
    lines.append(f"## 2. 今日已完成 ({len(done_today)} 项)")
    if done_today:
        for t in done_today[:8]:
            lines.append(f"- ✅ [#{t['id']}] {t['title']}")
    else:
        lines.append("- 暂无标记完成的待办（可用 `shadowmind_todo_upsert` 勾选完成）。")

    lines.append("")
    lines.append(f"## 3. 明日 ({tomorrow}) 待办队列 ({len(open_todos)} 项)")
    if open_todos:
        for t in open_todos[:8]:
            due_lbl = f" _(截止 {t['due_date']})_" if t["due_date"] else ""
            lines.append(f"- [#{t['id']}] **{t['priority']}** {t['title']}{due_lbl}")
    else:
        lines.append("- 明日暂无积压待办。")

    lines.append("")
    lines.append("## 4. 今日学习沉淀与系统健康")
    if distill["promoted_skills"]:
        lines.append(f"- 🧠 新提炼工作流技能: {', '.join(f'`{s}`' for s in distill['promoted_skills'])}")
    else:
        lines.append(f"- 🧠 已压缩工作片段: {distill['episodes_created']} 段；发现高频工作链 {len(distill['patterns_found'])} 条")
    lines.append(
        f"- 💾 本地存储: {storage_stat['db_size_kb']} KB / {int(storage_stat['max_db_mb'])} MB 上限"
        f"（本次已自动清理 {distill['compaction']['pruned_raw_events']} 条过期原始事件）"
    )
    lines.append(
        f"- 🪙 今日 Token 估算消耗: {token_stat['est_tokens_used']} / {token_stat['daily_limit']}"
        f" ({token_stat['usage_ratio']:.0%})"
    )

    markdown = "\n".join(lines).strip() + "\n"
    out_path = get_paths()["briefings_dir"] / f"{today}-evening.md"
    out_path.write_text(markdown, encoding="utf-8")

    popup_text = (
        f"今日完成 {len(done_today)} 项，明日待办 {len(open_todos)} 项，新沉淀片段 {distill['episodes_created']} 段。\n"
        f"本地占用仅 {storage_stat['db_size_kb']} KB。\n"
        + ("\n".join(f"• {t['priority']} {t['title']}" for t in open_todos[:3]) if open_todos else "• 明日待办已清空！")
    )
    return {
        "kind": "evening",
        "day": today,
        "file": str(out_path),
        "done_today_count": len(done_today),
        "tomorrow_todo_count": len(open_todos),
        "distill": distill,
        "popup_summary": popup_text,
        "markdown": markdown,
    }
