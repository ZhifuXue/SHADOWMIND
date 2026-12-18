"""macOS Native Observation, Computer-Use Control & Confirmation Popup Bridge.

Works out of the box with macOS built-in `osascript` / `screencapture` / `sips` / `pbcopy`,
and automatically upgrades to the compiled native `shadowmind-macbridge` Swift binary when present.
Gracefully degrades to a deterministic dry-run/test mode on non-macOS systems.
"""

from __future__ import annotations

import base64
import json
import os
import platform
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import get_paths, load_config
from .filters import filter_im_lines, is_work_im_line, normalize_app_key, redact_sensitive

IS_MACOS = platform.system() == "Darwin"

# Apps that SHADOWMIND refuses to inspect via UI snapshot to protect user privacy
PRIVACY_BLOCKED_APPS = {
    "wechat",
    "微信",
    "1password",
    "bitwarden",
    "keychain access",
    "钥匙串访问",
    "messages",
    "信息",
    "qq",
}

# Dangerous hotkeys blocked from automated execution without explicit override
BLOCKED_HOTKEYS = {
    "cmd+q",
    "command+q",
    "cmd+alt+esc",
    "cmd+option+esc",
    "ctrl+cmd+q",
    "cmd+shift+delete",
}

KEY_CODE_MAP = {
    "enter": 36,
    "return": 36,
    "tab": 48,
    "space": 49,
    "delete": 51,
    "backspace": 51,
    "esc": 53,
    "escape": 53,
    "left": 123,
    "right": 124,
    "down": 125,
    "up": 126,
}


def _bridge_bin() -> Optional[Path]:
    p = get_paths()["bin_dir"] / "shadowmind-macbridge"
    if p.exists() and os.access(str(p), os.X_OK):
        return p
    return None


def _run(cmd: List[str], timeout: int = 12, input_text: Optional[str] = None) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except FileNotFoundError:
        return 127, "", f"command not found: {cmd[0]}"
    except Exception as exc:
        return 1, "", str(exc)


def _as_escape(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _is_privacy_blocked_app(app_name: str, bundle_id: str = "") -> bool:
    ak = normalize_app_key(app_name, bundle_id)
    if ak == "wechat":
        return True
    low = (app_name or "").strip().lower()
    return any(b in low for b in PRIVACY_BLOCKED_APPS)


def _scrub_ui_nodes(app_name: str, nodes: List[Dict[str, Any]], cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Redact secrets from all UI nodes, and for JingMe drop casual/private chat text bubbles live."""
    cfg = cfg or load_config()
    is_jingme = normalize_app_key(app_name) == "jingme"
    cleaned: List[Dict[str, Any]] = []
    for n in nodes:
        role = n.get("role", "")
        lbl = redact_sensitive(n.get("label", ""), max_chars=140)
        if is_jingme and role in ("AXStaticText", "AXCell", "AXRow"):
            if not is_work_im_line(lbl, cfg=cfg):
                continue
        item = dict(n)
        item["label"] = lbl
        cleaned.append(item)
    return cleaned


def get_frontmost_context(capture_snippet: bool = True, max_snippet_chars: int = 420) -> Dict[str, Any]:
    """Read current active macOS app, window title, Chrome URL, and compact UI snippet without stealing focus."""
    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1" or not IS_MACOS:
        return {
            "ok": True,
            "simulated": True,
            "app": os.environ.get("SHADOWMIND_MOCK_APP", "IntelliJ IDEA"),
            "bundle_id": os.environ.get("SHADOWMIND_MOCK_BUNDLE", "com.jetbrains.intellij"),
            "title": os.environ.get("SHADOWMIND_MOCK_TITLE", "order-service – OrderController.java"),
            "url": os.environ.get("SHADOWMIND_MOCK_URL", ""),
            "snippet": os.environ.get("SHADOWMIND_MOCK_SNIPPET", ""),
            "idle_seconds": 0,
        }

    app_name = ""
    bundle_id = ""
    title = ""
    idle_sec = 0

    b = _bridge_bin()
    if b:
        rc, out, _ = _run([str(b), "frontmost"], timeout=5)
        if rc == 0 and out:
            try:
                data = json.loads(out)
                if data.get("ok"):
                    app_name = data.get("app", "")
                    bundle_id = data.get("bundleId", "")
                    title = data.get("title", "")
                    idle_sec = int(data.get("idleSeconds", 0))
            except Exception:
                pass

    if not app_name:
        script = r'''
        tell application "System Events"
            set p to first application process whose frontmost is true
            set appName to name of p
            set bid to ""
            try
                set bid to bundle identifier of p
            end try
            set winTitle to ""
            try
                set winTitle to name of front window of p
            end try
            return appName & "|||" & bid & "|||" & winTitle
        end tell
        '''
        rc, out, err = _run(["osascript", "-e", script], timeout=5)
        if rc != 0:
            return {"ok": False, "error": err or "osascript_failed"}
        parts = out.split("|||")
        app_name = parts[0].strip() if len(parts) > 0 else ""
        bundle_id = parts[1].strip() if len(parts) > 1 else ""
        title = parts[2].strip() if len(parts) > 2 else ""

    # Hard privacy short-circuit: never extract title/snippet from WeChat or password managers
    if _is_privacy_blocked_app(app_name, bundle_id):
        return {
            "ok": True,
            "app": app_name,
            "bundle_id": bundle_id,
            "title": "",
            "url": "",
            "snippet": "",
            "idle_seconds": idle_sec,
            "privacy_skipped": True,
        }

    # Chrome active tab URL & title (non-intrusive AppleScript, skips Incognito!)
    url = ""
    if "chrome" in app_name.lower() or "com.google.chrome" in bundle_id.lower():
        chrome_script = r'''
        tell application "Google Chrome"
            if (count of windows) > 0 then
                set w to front window
                if mode of w is "incognito" then
                    return "INCOGNITO|||INCOGNITO"
                end if
                set t to active tab of w
                return (URL of t) & "|||" & (title of t)
            end if
        end tell
        '''
        rc, out, _ = _run(["osascript", "-e", chrome_script], timeout=4)
        if rc == 0 and "|||" in out:
            u, ct = out.split("|||", 1)
            if u.strip() == "INCOGNITO":
                title = "Incognito"
                url = ""
            else:
                url = u.strip()
                if ct.strip():
                    title = ct.strip()

    # Lightweight Accessibility text snippet ONLY for JingMe/work apps (scrubbed live!)
    snippet = ""
    if capture_snippet and b and any(
        k in app_name.lower() for k in ("jingme", "京me", "咚咚", "timline", "joycode", "antigravity")
    ):
        ui = get_ui_snapshot(app_name=app_name, max_nodes=25, max_depth=4)
        if ui.get("ok"):
            texts = [
                n.get("label", "")
                for n in ui.get("nodes", [])
                if n.get("role") in ("AXStaticText", "AXTextArea", "AXCell") and len(n.get("label", "")) >= 4
            ]
            if normalize_app_key(app_name, bundle_id) == "jingme":
                texts = filter_im_lines(texts[-8:])
            snippet = redact_sensitive(" | ".join(texts[-6:]), max_chars=max_snippet_chars)

    return {
        "ok": True,
        "app": app_name,
        "bundle_id": bundle_id,
        "title": title,
        "url": url,
        "snippet": snippet,
        "idle_seconds": idle_sec,
    }


def get_ui_snapshot(app_name: str = "", max_nodes: int = 55, max_depth: int = 4) -> Dict[str, Any]:
    """Return structured macOS Accessibility UI elements (privacy-blocked apps refused, JingMe chitchat scrubbed live)."""
    if app_name and _is_privacy_blocked_app(app_name):
        return {
            "ok": False,
            "blocked_privacy": True,
            "error": f"App '{app_name}' is blocked by SHADOWMIND privacy policy (WeChat/personal/password apps are never inspected).",
        }

    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1" or not IS_MACOS:
        raw_nodes = [
            {"role": "AXStaticText", "label": "中午吃啥呀哈哈一起点奶茶", "bounds": {"x": 320, "y": 380, "w": 260, "h": 24}},
            {"role": "AXStaticText", "label": "@你 麻烦看下预发环境订单接口报错 ORD-992", "bounds": {"x": 320, "y": 420, "w": 360, "h": 24}},
            {"role": "AXTextArea", "label": "输入消息", "bounds": {"x": 320, "y": 680, "w": 460, "h": 64}},
            {"role": "AXButton", "label": "发送", "bounds": {"x": 790, "y": 710, "w": 64, "h": 30}},
        ]
        target = app_name or "JingMe"
        scrubbed = _scrub_ui_nodes(target, raw_nodes)
        return {
            "ok": True,
            "simulated": True,
            "app": target,
            "windowTitle": "订单核心研发群",
            "chitchat_scrubbed": True,
            "nodeCount": len(scrubbed),
            "nodes": scrubbed,
        }

    b = _bridge_bin()
    if b:
        cmd = [str(b), "ui-tree", "--depth", str(max_depth), "--max-nodes", str(max_nodes)]
        if app_name:
            cmd.extend(["--app", app_name])
        rc, out, err = _run(cmd, timeout=8)
        if rc == 0 and out:
            try:
                data = json.loads(out)
                detected_app = data.get("app") or app_name
                if _is_privacy_blocked_app(detected_app, data.get("bundleId", "")):
                    return {
                        "ok": False,
                        "blocked_privacy": True,
                        "error": f"Frontmost app '{detected_app}' is blocked by SHADOWMIND privacy policy.",
                    }
                data["nodes"] = _scrub_ui_nodes(detected_app, data.get("nodes", []))
                data["nodeCount"] = len(data["nodes"])
                data["chitchat_scrubbed"] = True
                return data
            except Exception:
                pass
        return {"ok": False, "error": err or out or "bridge_ui_tree_failed"}

    # Pure AppleScript fallback when Swift binary isn't compiled
    target = _as_escape(app_name) if app_name else ""
    script = f'''
    tell application "System Events"
        set p to first application process whose frontmost is true
        if "{target}" is not "" then
            try
                set p to first application process whose name contains "{target}"
            end try
        end if
        set outLines to {{}}
        try
            set w to front window of p
            set end of outLines to "WINDOW:" & (name of w)
            set elems to entire contents of w
            set lim to 0
            repeat with e in elems
                if lim >= {max_nodes} then exit repeat
                try
                    set r to role of e
                    set nm to ""
                    try
                        set nm to name of e
                    end try
                    if nm is missing value or nm is "" then
                        try
                            set nm to value of e as text
                        end try
                    end if
                    if nm is not missing value and nm is not "" then
                        set end of outLines to r & "|||" & nm
                        set lim to lim + 1
                    end if
                end try
            end repeat
        end try
        set AppleScript's text item delimiters to linefeed
        return outLines as text
    end tell
    '''
    rc, out, err = _run(["osascript", "-e", script], timeout=10)
    if rc != 0:
        return {"ok": False, "error": err or "accessibility_permission_required"}
    nodes = []
    win_title = ""
    for line in out.splitlines():
        if line.startswith("WINDOW:"):
            win_title = line[7:].strip()
        elif "|||" in line:
            r, lbl = line.split("|||", 1)
            nodes.append({"role": r.strip(), "label": redact_sensitive(lbl.strip(), max_chars=140)})
    return {"ok": True, "app": app_name or "frontmost", "windowTitle": win_title, "nodeCount": len(nodes), "nodes": nodes}


def capture_screenshot_b64(max_width: int = 1280, quality: int = 62) -> Dict[str, Any]:
    """Capture an on-demand compressed JPEG screenshot and immediately delete it from disk (zero storage bloat)."""
    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1" or not IS_MACOS:
        # 1x1 transparent PNG placeholder for unit tests
        tiny = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
        return {"ok": True, "simulated": True, "mime_type": "image/png", "size_kb": 0.1, "base64": tiny}

    tmp_dir = get_paths()["tmp_dir"]
    ts = int(time.time() * 1000)
    raw_png = tmp_dir / f"shot_{ts}.png"
    out_jpg = tmp_dir / f"shot_{ts}.jpg"
    try:
        rc, _, err = _run(["screencapture", "-x", "-t", "png", str(raw_png)], timeout=8)
        if rc != 0 or not raw_png.exists():
            return {"ok": False, "error": err or "screencapture_failed_check_screen_recording_permission"}

        # Downscale & compress with native macOS `sips` so token/bandwidth payload stays tiny
        rc2, _, _ = _run(
            ["sips", "-Z", str(max_width), "-s", "format", "jpeg", "-s", "formatOptions", str(quality), str(raw_png), "--out", str(out_jpg)],
            timeout=8,
        )
        final_file = out_jpg if (rc2 == 0 and out_jpg.exists()) else raw_png
        mime = "image/jpeg" if final_file == out_jpg else "image/png"
        data = final_file.read_bytes()
        return {
            "ok": True,
            "mime_type": mime,
            "size_kb": round(len(data) / 1024.0, 1),
            "base64": base64.b64encode(data).decode("ascii"),
        }
    finally:
        for f in (raw_png, out_jpg):
            try:
                if f.exists():
                    f.unlink()
            except Exception:
                pass


def focus_app(app_name: str) -> Dict[str, Any]:
    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1" or not IS_MACOS:
        return {"ok": True, "simulated": True, "app": app_name}
    rc, _, err = _run(["open", "-a", app_name], timeout=6)
    if rc == 0:
        return {"ok": True, "app": app_name}
    rc2, _, err2 = _run(["osascript", "-e", f'tell application "{_as_escape(app_name)}" to activate'], timeout=6)
    return {"ok": rc2 == 0, "app": app_name, "error": "" if rc2 == 0 else (err2 or err)}


def open_url(url: str) -> Dict[str, Any]:
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "Only http/https URLs are allowed."}
    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1" or not IS_MACOS:
        return {"ok": True, "simulated": True, "url": url}
    rc, _, err = _run(["open", url], timeout=6)
    return {"ok": rc == 0, "url": url, "error": "" if rc == 0 else err}


def click(x: int, y: int, right: bool = False, double: bool = False) -> Dict[str, Any]:
    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1" or not IS_MACOS:
        return {"ok": True, "simulated": True, "x": x, "y": y, "right": right, "double": double}
    b = _bridge_bin()
    if b:
        cmd = [str(b), "click", str(int(x)), str(int(y))]
        if right:
            cmd.append("--right")
        if double:
            cmd.append("--double")
        rc, out, err = _run(cmd, timeout=6)
        if rc == 0 and out:
            try:
                return json.loads(out)
            except Exception:
                return {"ok": True, "x": x, "y": y}
        return {"ok": False, "error": err or out}

    if shutil.which("cliclick"):
        action = ("dc" if double else ("rc" if right else "c")) + f":{int(x)},{int(y)}"
        rc, _, err = _run(["cliclick", action], timeout=6)
        return {"ok": rc == 0, "x": x, "y": y, "error": "" if rc == 0 else err}

    return {
        "ok": False,
        "error": "Native bridge not compiled yet. Run install.sh (or `swiftc -O swift/MacBridge.swift -o ~/.shadowmind/bin/shadowmind-macbridge`).",
    }


def click_by_label(label_query: str, app_name: str = "", double: bool = False) -> Dict[str, Any]:
    """Find a clickable UI element by label via macOS Accessibility tree and click its center."""
    snap = get_ui_snapshot(app_name=app_name, max_nodes=80, max_depth=5)
    if not snap.get("ok"):
        return snap
    q = (label_query or "").strip().lower()
    for node in snap.get("nodes", []):
        lbl = (node.get("label") or "").lower()
        bounds = node.get("bounds")
        if q and q in lbl and bounds:
            cx = int(bounds["x"] + bounds["w"] / 2)
            cy = int(bounds["y"] + bounds["h"] / 2)
            res = click(cx, cy, double=double)
            res["matched_element"] = node
            return res
    return {"ok": False, "error": f"No UI element matching '{label_query}' found in {app_name or 'frontmost app'}."}


def type_text(text: str, press_enter: bool = False) -> Dict[str, Any]:
    """Type arbitrary Unicode/Chinese text cleanly via clipboard-preserving Cmd+V paste."""
    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1" or not IS_MACOS:
        return {"ok": True, "simulated": True, "chars": len(text), "press_enter": press_enter}

    # Save user's previous clipboard so we never clobber what they copied!
    _, old_clip, _ = _run(["pbpaste"], timeout=3)
    rc_copy, _, err_copy = _run(["pbcopy"], timeout=3, input_text=text)
    if rc_copy != 0:
        return {"ok": False, "error": err_copy or "pbcopy_failed"}

    paste_script = 'tell application "System Events" to keystroke "v" using command down'
    rc_paste, _, err_paste = _run(["osascript", "-e", paste_script], timeout=5)
    time.sleep(0.12)

    if press_enter and rc_paste == 0:
        _run(["osascript", "-e", 'tell application "System Events" to key code 36'], timeout=4)

    # Restore previous clipboard silently
    if old_clip is not None:
        time.sleep(0.15)
        _run(["pbcopy"], timeout=3, input_text=old_clip)

    return {"ok": rc_paste == 0, "chars": len(text), "press_enter": press_enter, "error": "" if rc_paste == 0 else err_paste}


def press_hotkey(keys: str) -> Dict[str, Any]:
    """Send a macOS hotkey combo like 'cmd+k', 'cmd+shift+p', 'enter'."""
    norm = "+".join(p.strip().lower() for p in (keys or "").split("+") if p.strip())
    if norm in BLOCKED_HOTKEYS:
        return {"ok": False, "error": f"Hotkey '{keys}' is blocked by SHADOWMIND safety policy."}
    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1" or not IS_MACOS:
        return {"ok": True, "simulated": True, "keys": norm}

    parts = norm.split("+")
    key = parts[-1]
    mods = parts[:-1]
    mod_map = {
        "cmd": "command down",
        "command": "command down",
        "ctrl": "control down",
        "control": "control down",
        "alt": "option down",
        "option": "option down",
        "shift": "shift down",
    }
    using_list = [mod_map[m] for m in mods if m in mod_map]
    using_clause = f" using {{{', '.join(using_list)}}}" if using_list else ""

    if key in KEY_CODE_MAP:
        script = f'tell application "System Events" to key code {KEY_CODE_MAP[key]}{using_clause}'
    else:
        script = f'tell application "System Events" to keystroke "{_as_escape(key)}"{using_clause}'

    rc, _, err = _run(["osascript", "-e", script], timeout=5)
    return {"ok": rc == 0, "keys": norm, "error": "" if rc == 0 else err}


def scroll(dy: int = -5, dx: int = 0, x: Optional[int] = None, y: Optional[int] = None) -> Dict[str, Any]:
    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1" or not IS_MACOS:
        return {"ok": True, "simulated": True, "dx": dx, "dy": dy}
    b = _bridge_bin()
    if b:
        cmd = [str(b), "scroll", str(int(dy)), str(int(dx))]
        if x is not None and y is not None:
            cmd.extend([str(int(x)), str(int(y))])
        rc, out, err = _run(cmd, timeout=5)
        if rc == 0 and out:
            try:
                return json.loads(out)
            except Exception:
                return {"ok": True, "dx": dx, "dy": dy}
        return {"ok": False, "error": err or out}
    # Fallback: Page Down / Page Up keys
    code = 121 if dy < 0 else 116
    rc, _, err = _run(["osascript", "-e", f'tell application "System Events" to key code {code}'], timeout=4)
    return {"ok": rc == 0, "dx": dx, "dy": dy, "fallback": "page_key", "error": "" if rc == 0 else err}


def show_notification(title: str, subtitle: str, body: str) -> Dict[str, Any]:
    """Non-intrusive macOS Notification Center banner (never steals keyboard focus)."""
    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1" or not IS_MACOS:
        return {"ok": True, "simulated": True, "title": title, "body": body}
    script = (
        f'display notification "{_as_escape(body[:220])}" '
        f'with title "{_as_escape(title[:80])}" '
        f'subtitle "{_as_escape(subtitle[:80])}"'
    )
    rc, _, err = _run(["osascript", "-e", script], timeout=5)
    return {"ok": rc == 0, "error": "" if rc == 0 else err}


def show_confirm_dialog(
    title: str,
    message: str,
    allow_remember: bool = True,
    timeout_sec: int = 90,
) -> Dict[str, Any]:
    """Native macOS confirmation popup for important nodes ('重要节点弹窗确认').

    Returns decision in {'approve', 'remember', 'reject', 'timeout'}.
    """
    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1" or not IS_MACOS:
        mock_dec = os.environ.get("SHADOWMIND_MOCK_CONFIRM", "approve")
        return {"ok": True, "simulated": True, "decision": mock_dec}

    buttons = '{"拒绝", "允许并记住此类操作", "允许本次"}' if allow_remember else '{"拒绝", "允许本次"}'
    script = (
        f'set res to display dialog "{_as_escape(message[:700])}" '
        f'with title "SHADOWMIND · {_as_escape(title[:80])}" '
        f'buttons {buttons} default button "允许本次" cancel button "拒绝" '
        f'giving up after {int(timeout_sec)}\n'
        f'if gave up of res then return "timeout"\n'
        f'return button returned of res'
    )
    rc, out, err = _run(["osascript", "-e", script], timeout=int(timeout_sec) + 10)
    if rc != 0:
        # User clicked cancel ("拒绝") -> AppleScript returns exit code 1 / -128
        if "User canceled" in err or "-128" in err:
            return {"ok": True, "decision": "reject"}
        return {"ok": False, "decision": "reject", "error": err}

    if out == "timeout":
        return {"ok": True, "decision": "timeout"}
    if "记住" in out:
        return {"ok": True, "decision": "remember"}
    if "允许" in out:
        return {"ok": True, "decision": "approve"}
    return {"ok": True, "decision": "reject"}


def send_jingme_webhook(text: str, webhook_url: str) -> Dict[str, Any]:
    """Optional official JingMe Webhook sender (zero UI clicking required when configured)."""
    if not webhook_url or not webhook_url.startswith(("http://", "https://")):
        return {"ok": False, "error": "Invalid or empty JingMe webhook_url."}
    if os.environ.get("SHADOWMIND_MOCK_MACOS") == "1":
        return {"ok": True, "simulated": True, "sent_chars": len(text)}
    payload = json.dumps({"msgtype": "text", "text": {"content": text}}).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return {"ok": 200 <= resp.status < 300, "status": resp.status}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
