"""CLI utility for SHADOWMIND: status, doctor, briefings, TODOs, autonomy control, and storage compaction."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__
from .config import get_paths, load_config, save_config
from .daemon import run_observe_tick
from .learning import distill_day, generate_evening_briefing, generate_morning_briefing
from .macos_bridge import get_frontmost_context, show_confirm_dialog
from .storage import ShadowStore


def cmd_doctor() -> int:
    paths = get_paths()
    cfg = load_config()
    store = ShadowStore(cfg=cfg)
    try:
        stats = store.get_storage_stats()
        budget = store.get_token_budget_status()
        bridge_bin = paths["bin_dir"] / "shadowmind-macbridge"
        report = {
            "version": __version__,
            "os": platform.system(),
            "arch": platform.machine(),
            "python": platform.python_version(),
            "home_dir": str(paths["home"]),
            "swift_bridge_installed": bridge_bin.exists(),
            "swiftc_available": bool(shutil.which("swiftc")),
            "osascript_available": bool(shutil.which("osascript")),
            "autonomy_level": cfg.get("autonomy", {}).get("level"),
            "storage": stats,
            "token_budget": budget,
            "live_probe": get_frontmost_context(capture_snippet=False),
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    finally:
        store.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="shadowmind", description="SHADOWMIND macOS Self-Learning & Universal AI Harness Autopilot CLI")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("doctor", help="Check macOS permissions, Swift bridge, storage footprint & token budget")
    sub.add_parser("status", help="Show compact storage, autonomy, TODO & skill counts")
    sub.add_parser("observe", help="Run one passive observation tick")

    p_m = sub.add_parser("morning", help="Generate today's morning work briefing")
    p_m.add_argument("--popup", action="store_true")

    p_e = sub.add_parser("evening", help="Distill today's work & generate tomorrow's TODOs")
    p_e.add_argument("--popup", action="store_true")

    sub.add_parser("distill", help="Distill recent work events into episodes & skills")
    sub.add_parser("compact", help="Prune expired raw events & vacuum SQLite DB")

    p_todo = sub.add_parser("todo", help="List or add a TODO")
    p_todo.add_argument("--add", default="", help="Add a new TODO title")
    p_todo.add_argument("--done", type=int, default=0, help="Mark TODO ID as done")
    p_todo.add_argument("--prio", default="P1", choices=["P0", "P1", "P2"])
    p_todo.add_argument("--due", default="", help="YYYY-MM-DD or today/tomorrow/this_week")

    p_auto = sub.add_parser("autonomy", help="View or set autonomy level (L0/L1/L2/L3)")
    p_auto.add_argument("level", nargs="?", choices=["L0", "L1", "L2", "L3"])

    p_purge = sub.add_parser("purge", help="Immediately erase any locally stored entries matching a keyword")
    p_purge.add_argument("--match", required=True, help="Keyword to purge across all local tables")

    p_upd = sub.add_parser("update", help="Check for updates, pop up upgrade dialog, or apply seamless upgrade")
    p_upd.add_argument("--popup", action="store_true", help="Pop up native macOS upgrade dialog if a newer build exists")
    p_upd.add_argument("--apply", action="store_true", help="Immediately apply seamless upgrade")

    args = parser.parse_args(argv)
    if args.cmd == "doctor":
        return cmd_doctor()
    if args.cmd == "update":
        from .updater import apply_seamless_upgrade, check_for_update, maybe_prompt_update

        if args.apply:
            print(json.dumps(apply_seamless_upgrade(), ensure_ascii=False, indent=2))
        elif args.popup:
            print(json.dumps(maybe_prompt_update(force_popup=True), ensure_ascii=False, indent=2))
        else:
            print(json.dumps(check_for_update(), ensure_ascii=False, indent=2))
        return 0

    cfg = load_config()
    store = ShadowStore(cfg=cfg)
    try:
        if args.cmd in (None, "status"):
            out = {
                "version": __version__,
                "autonomy": cfg.get("autonomy", {}).get("level"),
                "strict_work_only": cfg.get("filters", {}).get("strict_work_only", True),
                "storage": store.get_storage_stats(),
                "token_budget": store.get_token_budget_status(),
            }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "observe":
            print(json.dumps(run_observe_tick(store, cfg), ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "morning":
            res = generate_morning_briefing(store)
            if args.popup:
                show_confirm_dialog("晨间工作梳理", res["popup_summary"], allow_remember=False, timeout_sec=45)
            print(res["markdown"])
            return 0
        if args.cmd == "evening":
            res = generate_evening_briefing(store)
            if args.popup:
                show_confirm_dialog("晚间复盘 & 明日 TODO", res["popup_summary"], allow_remember=False, timeout_sec=45)
            print(res["markdown"])
            return 0
        if args.cmd == "distill":
            print(json.dumps(distill_day(store), ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "compact":
            print(json.dumps(store.compact_and_prune(), ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "todo":
            if args.done:
                print(json.dumps(store.upsert_todo(todo_id=args.done, title="", status="done"), ensure_ascii=False, indent=2))
            elif args.add:
                print(json.dumps(store.upsert_todo(title=args.add, priority=args.prio, due_date=args.due), ensure_ascii=False, indent=2))
            else:
                print(json.dumps(store.list_todos(status="open"), ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "autonomy":
            if args.level:
                cfg["autonomy"]["level"] = args.level
                save_config(cfg)
            print(json.dumps({"level": cfg["autonomy"]["level"], "trust_rules": store.list_trust_rules()}, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "purge":
            print(json.dumps(store.purge_matching(args.match), ensure_ascii=False, indent=2))
            return 0
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
