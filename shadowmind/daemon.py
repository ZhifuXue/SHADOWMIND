"""Ultra-low-CPU background observer daemon & morning/evening briefing scheduler for macOS."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict

from .config import get_paths, load_config
from .filters import classify_observation
from .learning import distill_day, generate_evening_briefing, generate_morning_briefing
from .macos_bridge import get_frontmost_context, show_confirm_dialog, show_notification
from .storage import ShadowStore
from .updater import maybe_prompt_update

_RUNNING = True


def _handle_stop(_signum: int, _frame: Any) -> None:
    global _RUNNING
    _RUNNING = False


def _state_path() -> Path:
    return get_paths()["home"] / "scheduler_state.json"


def _load_state() -> Dict[str, Any]:
    p = _state_path()
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_state(state: Dict[str, Any]) -> None:
    _state_path().write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _parse_hhmm(hhmm: str) -> tuple[int, int]:
    try:
        h, m = hhmm.strip().split(":")
        return int(h), int(m)
    except Exception:
        return 9, 15


def run_observe_tick(store: ShadowStore, cfg: Dict[str, Any], dwell_sec: int = 8) -> Dict[str, Any]:
    obs_cfg = cfg.get("observer", {})
    if not obs_cfg.get("enabled", True):
        return {"skipped": True, "reason": "observer_disabled"}

    ctx = get_frontmost_context(
        capture_snippet=bool(obs_cfg.get("capture_ui_snippet", True)),
        max_snippet_chars=int(obs_cfg.get("max_snippet_chars", 420)),
    )
    if not ctx.get("ok"):
        return {"skipped": True, "reason": ctx.get("error", "context_unavailable")}

    idle_sec = int(ctx.get("idle_seconds", 0))
    if idle_sec >= int(obs_cfg.get("idle_threshold_sec", 90)):
        return {"skipped": True, "reason": "user_idle", "idle_seconds": idle_sec}

    decision = classify_observation(
        app_name=ctx.get("app", ""),
        window_title=ctx.get("title", ""),
        url=ctx.get("url", ""),
        snippet=ctx.get("snippet", ""),
        bundle_id=ctx.get("bundle_id", ""),
        cfg=cfg,
    )
    res = store.record_observation(decision, dwell_sec=dwell_sec)
    res["app_key"] = decision.app_key
    res["category"] = decision.category
    return res


def check_daily_schedule(store: ShadowStore, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Trigger morning briefing (早上梳理) and evening review (晚上梳理 TODO + 蒸馏学习) once per day."""
    sched = cfg.get("schedule", {})
    now = datetime.now()
    today = date.today().isoformat()
    state = _load_state()
    triggered: Dict[str, Any] = {}

    mh, mm = _parse_hhmm(sched.get("morning_briefing_time", "09:15"))
    eh, em = _parse_hhmm(sched.get("evening_review_time", "18:45"))

    if state.get("last_morning_day") != today and (now.hour, now.minute) >= (mh, mm) and now.hour < 14:
        brief = generate_morning_briefing(store, today)
        state["last_morning_day"] = today
        _save_state(state)
        triggered["morning"] = brief["file"]
        if sched.get("auto_popup_morning", True):
            show_notification("SHADOWMIND · 晨间工作梳理", f"{today} 今日重点", brief["popup_summary"])
            if brief["overdue_count"] > 0 or brief["open_todo_count"] > 0:
                show_confirm_dialog(
                    "晨间工作梳理已就绪",
                    brief["popup_summary"] + f"\n\n完整简报已保存：{brief['file']}\n在 Antigravity / JoyCode 中说「查看晨间梳理」即可展开执行。",
                    allow_remember=False,
                    timeout_sec=45,
                )

    if state.get("last_evening_day") != today and (now.hour, now.minute) >= (eh, em):
        brief = generate_evening_briefing(store, today)
        state["last_evening_day"] = today
        _save_state(state)
        triggered["evening"] = brief["file"]
        if sched.get("auto_popup_evening", True):
            show_notification("SHADOWMIND · 晚间复盘与明日 TODO", f"{today} 记忆蒸馏完成", brief["popup_summary"])
            show_confirm_dialog(
                "晚间复盘 & 明日 TODO 确认",
                brief["popup_summary"] + f"\n\n完整复盘已保存：{brief['file']}\n在 Antigravity / JoyCode 中可继续勾选或调整明日待办。",
                allow_remember=False,
                timeout_sec=45,
            )

    return triggered


def run_daemon_loop() -> None:
    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    cfg = load_config()
    store = ShadowStore(cfg=cfg)
    tick_count = 0
    try:
        # Lightweight startup update check (respects 4h interval & snooze state)
        try:
            maybe_prompt_update(force_popup=False)
        except Exception:
            pass

        while _RUNNING:
            cfg = load_config()
            obs_cfg = cfg.get("observer", {})
            poll_sec = max(3, int(obs_cfg.get("poll_interval_sec", 8)))
            idle_backoff = max(poll_sec, int(obs_cfg.get("idle_backoff_sec", 30)))

            res = run_observe_tick(store, cfg, dwell_sec=poll_sec)
            tick_count += 1

            # Check morning/evening schedule every ~60 seconds
            if tick_count % max(1, 60 // poll_sec) == 0:
                check_daily_schedule(store, cfg)

            # Check for updates every ~30 min (internally throttled by check_interval_hours=4)
            if tick_count % max(1, 1800 // poll_sec) == 0:
                try:
                    maybe_prompt_update(force_popup=False)
                except Exception:
                    pass

            # Periodic lightweight compaction every ~6 hours
            if tick_count % max(1, (6 * 3600) // poll_sec) == 0:
                store.compact_and_prune()

            sleep_for = idle_backoff if res.get("reason") == "user_idle" else poll_sec
            for _ in range(sleep_for):
                if not _RUNNING:
                    break
                time.sleep(1)
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SHADOWMIND ultra-low-CPU macOS background observer & scheduler")
    parser.add_argument("--once", action="store_true", help="Run one observation tick and exit")
    parser.add_argument("--morning", action="store_true", help="Generate morning briefing now")
    parser.add_argument("--evening", action="store_true", help="Generate evening wrap-up & tomorrow TODOs now")
    parser.add_argument("--distill", action="store_true", help="Run daily memory distillation & compaction now")
    parser.add_argument("--compact", action="store_true", help="Compact & prune local SQLite storage now")
    parser.add_argument("--check-update", action="store_true", help="Check for updates and pop up dialog if a newer version exists")
    parser.add_argument("--popup", action="store_true", help="Also show native macOS popup when running --morning/--evening")
    args = parser.parse_args(argv)

    if args.check_update:
        print(json.dumps(maybe_prompt_update(force_popup=True), ensure_ascii=False, indent=2))
        return 0

    cfg = load_config()
    store = ShadowStore(cfg=cfg)
    try:
        if args.once:
            print(json.dumps(run_observe_tick(store, cfg), ensure_ascii=False, indent=2))
            return 0
        if args.morning:
            res = generate_morning_briefing(store)
            if args.popup:
                show_confirm_dialog("晨间工作梳理", res["popup_summary"], allow_remember=False, timeout_sec=45)
            print(res["markdown"])
            return 0
        if args.evening:
            res = generate_evening_briefing(store)
            if args.popup:
                show_confirm_dialog("晚间复盘 & 明日 TODO", res["popup_summary"], allow_remember=False, timeout_sec=45)
            print(res["markdown"])
            return 0
        if args.distill:
            print(json.dumps(distill_day(store), ensure_ascii=False, indent=2))
            return 0
        if args.compact:
            print(json.dumps(store.compact_and_prune(), ensure_ascii=False, indent=2))
            return 0
    finally:
        store.close()

    run_daemon_loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
