"""Dual-check (version + buildTimestamp) auto-updater with proactive native macOS upgrade popup."""

from __future__ import annotations

import json
import os
import platform
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .config import get_paths, load_config
from .macos_bridge import IS_MACOS, _as_escape, _run, show_notification

DEFAULT_MANIFEST_URLS = [
    "https://zhifuxue.github.io/SHADOWMIND/manifest.json",
    "https://raw.githubusercontent.com/ZhifuXue/SHADOWMIND/main/release-manifest.json",
]
DEFAULT_INSTALL_URLS = [
    "https://zhifuxue.github.io/SHADOWMIND/install.sh",
    "https://raw.githubusercontent.com/ZhifuXue/SHADOWMIND/main/install.sh",
]


def _parse_semver(v: str) -> Tuple[int, ...]:
    nums = []
    for part in (v or "0.0.0").lstrip("vV").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        nums.append(int(digits) if digits else 0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums[:3])


def _updater_state_path() -> Path:
    return get_paths()["home"] / "updater_state.json"


def _load_updater_state() -> Dict[str, Any]:
    p = _updater_state_path()
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_updater_state(state: Dict[str, Any]) -> None:
    _updater_state_path().write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def get_local_build_meta() -> Dict[str, Any]:
    """Read local installed version & buildTimestamp from ~/.shadowmind/app/build-meta.json (or package fallback)."""
    candidates = [
        get_paths()["home"] / "app" / "build-meta.json",
        Path(__file__).resolve().parent.parent / "build-meta.json",
    ]
    for p in candidates:
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                return {
                    "version": str(data.get("version", __version__)),
                    "buildTimestamp": int(data.get("buildTimestamp", 0)),
                    "commit": str(data.get("commit", "")),
                }
            except Exception:
                pass
    return {"version": __version__, "buildTimestamp": 0, "commit": ""}


def fetch_remote_manifest(urls: Optional[List[str]] = None, timeout: int = 6) -> Optional[Dict[str, Any]]:
    """Fetch freshest remote release manifest across configured endpoints."""
    cfg = load_config()
    targets = urls or cfg.get("updater", {}).get("manifest_urls") or DEFAULT_MANIFEST_URLS
    best: Optional[Dict[str, Any]] = None
    for u in targets:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": f"SHADOWMIND/{__version__}", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    continue
                data = json.loads(resp.read().decode("utf-8"))
                if data and data.get("version"):
                    if not best or int(data.get("buildTimestamp", 0)) > int(best.get("buildTimestamp", 0)):
                        best = data
        except Exception:
            continue
    return best


def is_newer_build(local_meta: Dict[str, Any], remote_manifest: Dict[str, Any]) -> bool:
    """Dual-check: newer semantic version OR same version with strictly newer buildTimestamp."""
    lv = _parse_semver(str(local_meta.get("version", "0.0.0")))
    rv = _parse_semver(str(remote_manifest.get("version", "0.0.0")))
    if rv > lv:
        return True
    if rv == lv:
        lt = int(local_meta.get("buildTimestamp", 0))
        rt = int(remote_manifest.get("buildTimestamp", 0))
        if lt > 0 and rt > lt:
            return True
    return False


def check_for_update(remote_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    local_meta = get_local_build_meta()
    remote = remote_override if remote_override is not None else fetch_remote_manifest()
    if not remote:
        return {"ok": False, "update_available": False, "local": local_meta, "error": "manifest_unreachable"}

    has_update = is_newer_build(local_meta, remote)
    build_key = f"{remote.get('version')}:{remote.get('buildTimestamp', 0)}"
    return {
        "ok": True,
        "update_available": has_update,
        "build_key": build_key,
        "local": local_meta,
        "remote": {
            "version": remote.get("version"),
            "buildTimestamp": int(remote.get("buildTimestamp", 0)),
            "buildTimeISO": remote.get("buildTimeISO", ""),
            "commit": remote.get("commit", ""),
            "notes": remote.get("notes", ""),
            "portalUrl": remote.get("portalUrl", "https://zhifuxue.github.io/SHADOWMIND/"),
        },
    }


def show_update_popup(update_info: Dict[str, Any], timeout_sec: int = 90) -> Dict[str, Any]:
    """Proactively show a native macOS dialog when an update is detected ('检测到升级主动弹窗').

    Returns decision in {'upgrade', 'later', 'ignore', 'timeout'}.
    """
    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1" or not IS_MACOS:
        mock = os.environ.get("SHADOWMIND_MOCK_UPDATE_CHOICE", "later")
        return {"ok": True, "simulated": True, "decision": mock}

    local = update_info.get("local", {})
    remote = update_info.get("remote", {})
    notes = str(remote.get("notes", "")).strip()[:280]
    msg = (
        f"检测到 SHADOWMIND 新版本可无损升级！\n\n"
        f"当前版本: v{local.get('version', '?')} ({local.get('commit') or 'local'})\n"
        f"最新版本: v{remote.get('version', '?')} ({remote.get('commit') or 'latest'})\n"
        f"更新说明: {notes or '性能优化与体验提升'}\n\n"
        f"升级将 100% 保留你的本地记忆库、待办、已学 Skill 与隐私配置。"
    )
    script = (
        f'set res to display dialog "{_as_escape(msg)}" '
        f'with title "SHADOWMIND · 发现新版本" '
        f'buttons {{"忽略此版本", "稍后提醒", "立即无损升级"}} '
        f'default button "立即无损升级" cancel button "稍后提醒" '
        f'giving up after {int(timeout_sec)}\n'
        f'if gave up of res then return "timeout"\n'
        f'return button returned of res'
    )
    rc, out, err = _run(["osascript", "-e", script], timeout=int(timeout_sec) + 10)
    if rc != 0:
        if "User canceled" in err or "-128" in err:
            return {"ok": True, "decision": "later"}
        return {"ok": False, "decision": "later", "error": err}
    if out == "timeout":
        return {"ok": True, "decision": "timeout"}
    if "立即" in out:
        return {"ok": True, "decision": "upgrade"}
    if "忽略" in out:
        return {"ok": True, "decision": "ignore"}
    return {"ok": True, "decision": "later"}


def apply_seamless_upgrade(install_urls: Optional[List[str]] = None) -> Dict[str, Any]:
    """Run zero-loss upgrade via official install.sh (preserves ~/.shadowmind memory & learned skills)."""
    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1":
        return {"ok": True, "simulated": True, "upgraded": True}

    cfg = load_config()
    urls = install_urls or cfg.get("updater", {}).get("install_urls") or DEFAULT_INSTALL_URLS
    last_err = ""
    for url in urls:
        try:
            proc = subprocess.run(
                ["bash", "-c", f'curl -fsSL "{url}" | bash'],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if proc.returncode == 0:
                show_notification("SHADOWMIND · 升级完成", "无损覆盖升级成功", "所有记忆、TODO 与已学技能已 100% 保留。")
                return {"ok": True, "upgraded": True, "source": url}
            last_err = proc.stderr.strip() or proc.stdout.strip()
        except Exception as exc:
            last_err = str(exc)
    return {"ok": False, "upgraded": False, "error": last_err or "upgrade_failed"}


def maybe_prompt_update(force_popup: bool = False, remote_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Check for update and proactively pop up native macOS dialog if a new version is found."""
    cfg = load_config()
    upd_cfg = cfg.get("updater", {})
    if not force_popup and not upd_cfg.get("enabled", True):
        return {"ok": True, "skipped": True, "reason": "updater_disabled"}

    now = int(time.time())
    state = _load_updater_state()
    check_interval = int(upd_cfg.get("check_interval_hours", 4)) * 3600
    snooze_sec = int(upd_cfg.get("snooze_hours", 12)) * 3600

    if not force_popup and (now - int(state.get("last_check_ts", 0))) < check_interval:
        return {"ok": True, "skipped": True, "reason": "check_interval_not_elapsed"}

    info = check_for_update(remote_override=remote_override)
    state["last_check_ts"] = now
    _save_updater_state(state)

    if not info.get("ok") or not info.get("update_available"):
        return info

    build_key = info.get("build_key", "")
    if not force_popup:
        if state.get("ignored_build_key") == build_key:
            info["popup_skipped"] = "ignored_by_user"
            return info
        if state.get("snoozed_build_key") == build_key and now < int(state.get("snooze_until_ts", 0)):
            info["popup_skipped"] = "snoozed"
            return info

    if upd_cfg.get("auto_popup", True) or force_popup:
        show_notification(
            "SHADOWMIND · 发现新版本",
            f"v{info['remote']['version']} 可无损升级",
            "即将弹出升级确认窗口，升级 100% 保留本地记忆与技能。",
        )
        dlg = show_update_popup(info)
        decision = dlg.get("decision", "later")
        info["user_decision"] = decision
        if decision == "upgrade":
            info["upgrade_result"] = apply_seamless_upgrade()
            if info["upgrade_result"].get("ok"):
                state["last_upgraded_key"] = build_key
                _save_updater_state(state)
        elif decision == "ignore":
            state["ignored_build_key"] = build_key
            _save_updater_state(state)
        else:
            state["snoozed_build_key"] = build_key
            state["snooze_until_ts"] = now + snooze_sec
            _save_updater_state(state)

    return info
