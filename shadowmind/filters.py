"""Deterministic local privacy redaction, app/channel classification, and zero-token signal filtering."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

# Secret / PII redaction patterns executed strictly locally BEFORE persistence or LLM exposure.
REDACTION_RULES: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1[REDACTED_TOKEN]"),
    (re.compile(r"\b(sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{30,}|xox[baprs]-[A-Za-z0-9\-]{12,})\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)(password|passwd|pwd|secret|api[_-]?key|access[_-]?token|private[_-]?key)\s*[:=]\s*['\"]?([^\s'\",;]{6,})['\"]?"), r"\1=[REDACTED]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    # Chinese Resident ID (18 digits, handles adjacent CJK chars like '身份证1101...')
    (re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"), "[REDACTED_ID]"),
    # Chinese mobile phone numbers (11 digits)
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[REDACTED_PHONE]"),
    # Bank card numbers (16-19 digits)
    (re.compile(r"(?<!\d)(?:62\d{14,17}|4\d{15}|5[1-5]\d{14})(?!\d)"), "[REDACTED_CARD]"),
]

# Strong technical/work entity regexes (tickets, PRs, code errors, work domains, API paths)
WORK_ENTITY_RE = re.compile(
    r"(?:"
    r"\b[A-Z]{2,8}-\d{2,6}\b|"                    # Jira/ticket IDs e.g. ORD-1234
    r"\b(?:PR|MR|CR)\s*#?\d+\b|"                  # PR #42
    r"\b(?:Exception|Error|Timeout|OOM|50[0-4]|40[134]|NullPointer|StackTrace)\b|"
    r"https?://(?:github\.com|gitlab|coding\.jd\.com|jone\.jd\.com|jdos\.jd\.com|cf\.jd\.com|joyspace\.jd\.com|jagile\.jd\.com|jira|confluence|grafana|kibana)|"
    r"/api/v\d+/[a-zA-Z0-9_\-/]+|"                # API paths
    r"\b[A-Za-z0-9_]+\.(?:java|kt|py|go|ts|tsx|js|sql|yml|yaml|xml|json)\b"
    r")",
    re.IGNORECASE,
)

TODO_PATTERNS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?:P0|P1|线上故障|紧急|回滚|马上|立刻|急需|阻断)"), "P0"),
    (re.compile(r"(?:今天下班前|今晚|今日内|DDL|deadline|截止|提测|发布|上线|发版|联调|审批|评审|排查|修复|fix|PR|CR|麻烦看下|帮忙看下|跟进|确认一下)", re.IGNORECASE), "P1"),
    (re.compile(r"(?:明天|本周|周报|日报|文档|整理|优化|重构|TODO|待办|计划|调研)", re.IGNORECASE), "P2"),
]

DUE_PATTERNS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?:今天下班前|今日|今晚|今天)"), "today"),
    (re.compile(r"(?:明天|明日)"), "tomorrow"),
    (re.compile(r"(?:本周|这周|周五前)"), "this_week"),
]


@dataclass
class FilterDecision:
    keep: bool
    category: str  # work_im | work_ide | work_ai | work_web | ignored_app | ignored_chitchat | ignored_privacy | ignored_noise
    app_key: str
    reason: str
    signal_score: int = 0
    project: str = ""
    file_or_channel: str = ""
    redacted_title: str = ""
    redacted_url: str = ""
    redacted_snippet: str = ""
    candidate_todo: Optional[Dict[str, str]] = None


def redact_sensitive(text: str, max_chars: int = 0) -> str:
    if not text:
        return ""
    cleaned = text
    for pattern, repl in REDACTION_RULES:
        cleaned = pattern.sub(repl, cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if max_chars > 0 and len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 1].rstrip() + "…"
    return cleaned


def content_hash(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update((p or "").encode("utf-8", errors="ignore"))
        h.update(b"\x1f")
    return h.hexdigest()[:16]


def normalize_app_key(app_name: str, bundle_id: str = "") -> str:
    low_app = (app_name or "").strip().lower()
    low_bid = (bundle_id or "").strip().lower()

    if any(k in low_app for k in ("wechat", "微信")) or "xinwechat" in low_bid:
        return "wechat"
    if any(k in low_app for k in ("jingme", "京me", "咚咚", "timline")) or any(
        k in low_bid for k in ("com.jd.jm", "com.jd.timline", "com.jd.dongdong")
    ):
        return "jingme"
    if any(k in low_app for k in ("intellij", "idea")) or "jetbrains.intellij" in low_bid:
        return "intellij"
    if any(k in low_app for k in ("joycode", "joycoder")) or "joycode" in low_bid:
        return "joycode"
    if "antigravity" in low_app or "antigravity" in low_bid:
        return "antigravity"
    if "chrome" in low_app or "com.google.chrome" in low_bid:
        return "chrome"
    return low_app or low_bid or "unknown"


def _extract_intellij_meta(window_title: str) -> Tuple[str, str]:
    """Parse typical macOS IntelliJ IDEA window title: 'projectName – FileName.java [module]'."""
    if not window_title:
        return "", ""
    parts = re.split(r"\s+[–—-]\s+", window_title)
    project = parts[0].strip() if parts else ""
    file_name = parts[1].strip() if len(parts) > 1 else ""
    return project[:80], file_name[:100]


def is_work_im_line(text: str, cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Strict fail-closed check for a single IM message bubble/line.

    Returns True ONLY when the line contains zero personal/privacy/chitchat signals
    AND has clear positive work evidence. Never preserves casual chat or private life details.
    """
    from .config import DEFAULT_CONFIG

    cfg = cfg or DEFAULT_CONFIG
    flt_cfg = cfg.get("filters", {})
    cleaned = redact_sensitive(text or "")
    if len(cleaned) < 4:
        return False
    low = cleaned.lower()

    # 1. Absolute zero-tolerance block for personal / private life topics
    privacy_kws = [k.lower() for k in flt_cfg.get("personal_privacy_keywords", [])]
    if any(k and k in low for k in privacy_kws):
        return False

    # 2. Block casual chitchat phrases
    chitchat_phrases = [p.lower() for p in flt_cfg.get("chitchat_phrases", [])]
    if any(p and p in low for p in chitchat_phrases):
        return False

    # 3. Require explicit positive work evidence (fail-closed!)
    work_kws = [k.lower() for k in flt_cfg.get("work_signal_keywords", [])]
    # Note: bare '@' alone in casual chat shouldn't bypass strict filter; count concrete work keywords
    concrete_work_hits = sum(1 for kw in work_kws if kw and kw != "@" and kw in low)
    has_tech_entity = bool(WORK_ENTITY_RE.search(cleaned))
    return concrete_work_hits >= 1 or has_tech_entity


def filter_im_lines(lines: List[str], cfg: Optional[Dict[str, Any]] = None) -> List[str]:
    """Scrub a list of raw IM lines so ONLY verified work lines survive (chitchat/privacy dropped)."""
    kept: List[str] = []
    for line in lines:
        if is_work_im_line(line, cfg=cfg):
            kept.append(redact_sensitive(line, max_chars=180))
    return kept


def _extract_candidate_todo(
    app_key: str,
    title: str,
    snippet: str,
    source_ref: str,
) -> Optional[Dict[str, str]]:
    combined = f"{title} {snippet}".strip()
    if not combined:
        return None
    priority = ""
    for pat, prio in TODO_PATTERNS:
        if pat.search(combined):
            priority = prio
            break
    if not priority:
        return None

    # Only auto-extract TODOs from actionable work messages or explicit TODO markers
    if app_key == "jingme":
        action_verb = re.search(
            r"(?:麻烦|帮忙|请|需要|记得|确认|排查|修复|评审|联调|上线|发布|回滚|截止|DDL|跟进|处理|回复|看下|搞一下|对齐|同步|TODO|待办)",
            combined,
            re.IGNORECASE,
        )
        if not action_verb:
            return None
    elif app_key in ("intellij", "joycode", "antigravity", "chrome"):
        explicit = re.search(r"(?:TODO|FIXME|PR|Pull Request|Review|故障|告警|工单|Jira|Issue)", combined, re.IGNORECASE)
        if not explicit:
            return None

    due_hint = "today"
    for pat, label in DUE_PATTERNS:
        if pat.search(combined):
            due_hint = label
            break

    base_text = snippet if (app_key == "jingme" and snippet) else title
    base_text = redact_sensitive(base_text, max_chars=90)
    if not base_text:
        return None
    todo_title = f"[{app_key}] {base_text}"
    return {
        "title": todo_title[:110],
        "detail": redact_sensitive(snippet or title, max_chars=260),
        "priority": priority,
        "source_app": app_key,
        "source_ref": source_ref[:140],
        "due_hint": due_hint,
    }


def classify_observation(
    app_name: str,
    window_title: str,
    url: str = "",
    snippet: str = "",
    bundle_id: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> FilterDecision:
    """Classify a desktop observation strictly locally with zero LLM tokens (fail-closed for IM & privacy)."""
    from .config import DEFAULT_CONFIG

    cfg = cfg or DEFAULT_CONFIG
    obs_cfg = cfg.get("observer", {})
    flt_cfg = cfg.get("filters", {})

    app_key = normalize_app_key(app_name, bundle_id)
    max_snip = int(obs_cfg.get("max_snippet_chars", 420))
    r_title = redact_sensitive(window_title, max_chars=160)
    r_url = redact_sensitive(url, max_chars=240)
    r_snip = redact_sensitive(snippet, max_chars=max_snip)

    # 1. Hard-ignore WeChat & privacy-sensitive apps
    ignored_apps = {a.lower() for a in obs_cfg.get("ignored_apps", [])}
    ignored_bids = {b.lower() for b in obs_cfg.get("ignored_bundle_ids", [])}
    if (
        (flt_cfg.get("ignore_wechat", True) and app_key == "wechat")
        or (app_name or "").strip().lower() in ignored_apps
        or (bundle_id or "").strip().lower() in ignored_bids
    ):
        return FilterDecision(
            keep=False,
            category="ignored_app",
            app_key=app_key,
            reason="App is on privacy/chitchat ignore list (e.g., WeChat or password manager).",
        )

    # 2. Check hard privacy / personal keywords in title/url/snippet
    low_title = r_title.lower()
    low_url = r_url.lower()
    combined_low = f"{r_title} {r_url} {r_snip}".lower()

    if any(k in low_title for k in ("incognito", "无痕", "private browsing", "隐私窗口", "1password", "密码", "付款", "支付密码")):
        return FilterDecision(
            keep=False,
            category="ignored_privacy",
            app_key=app_key,
            reason="Privacy/incognito/payment window skipped.",
        )

    privacy_kws = [k.lower() for k in flt_cfg.get("personal_privacy_keywords", [])]
    title_url_low = f"{r_title} {r_url}".lower()
    if app_key in ("jingme", "chrome") and any(k and k in title_url_low for k in privacy_kws):
        return FilterDecision(
            keep=False,
            category="ignored_privacy",
            app_key=app_key,
            reason="Personal/private-life window or URL blocked from persistence.",
        )
    if app_key == "chrome" and any(k and k in combined_low for k in privacy_kws):
        return FilterDecision(
            keep=False,
            category="ignored_privacy",
            app_key=app_key,
            reason="Personal/private-life Chrome content blocked from persistence.",
        )
    if app_key == "jingme" and "|" not in r_snip and any(k and k in combined_low for k in privacy_kws):
        return FilterDecision(
            keep=False,
            category="ignored_privacy",
            app_key=app_key,
            reason="Personal/private-life JingMe message blocked from persistence.",
        )

    # 3. Only monitor configured target work apps (keeps DB tiny & zero noise!)
    monitored_apps = {a.lower() for a in obs_cfg.get("monitored_apps", [])}
    monitored_bids = {b.lower() for b in obs_cfg.get("monitored_bundle_ids", [])}
    is_target = (
        app_key in ("jingme", "intellij", "joycode", "chrome", "antigravity")
        or (app_name or "").strip().lower() in monitored_apps
        or (bundle_id or "").strip().lower() in monitored_bids
    )
    if not is_target:
        return FilterDecision(
            keep=False,
            category="ignored_noise",
            app_key=app_key,
            reason="App not in monitored work-channel list.",
        )

    work_kws = [k.lower() for k in flt_cfg.get("work_signal_keywords", []) if k and k != "@"]
    work_hits = sum(1 for kw in work_kws if kw in combined_low)
    has_tech_entity = bool(WORK_ENTITY_RE.search(f"{r_title} {r_url} {r_snip}"))

    # 4. JingMe (京Me): STRICT FAIL-CLOSED WORK-ONLY GATE (never save chitchat or private chat!)
    if app_key == "jingme":
        strict_mode = bool(flt_cfg.get("strict_work_only", True))
        chitchat_titles = [k.lower() for k in flt_cfg.get("chitchat_chat_titles", [])]
        chitchat_phrases = [k.lower() for k in flt_cfg.get("chitchat_phrases", [])]
        trusted_groups = [g.lower() for g in cfg.get("jingme", {}).get("trusted_work_groups", [])]

        in_trusted_group = any(g and g in low_title for g in trusted_groups)
        title_is_chitchat = any(k and k in low_title for k in chitchat_titles)
        chitchat_hits = sum(1 for p in chitchat_phrases if p and p in combined_low)

        # Always reject casual/lifestyle group titles outright
        if title_is_chitchat:
            return FilterDecision(
                keep=False,
                category="ignored_chitchat",
                app_key="jingme",
                reason="JingMe casual/chitchat group blocked (never stored).",
            )

        # Line-level scrubbing if snippet contains multiple '|'-separated chat bubbles
        scrubbed_snippet = r_snip
        if r_snip and "|" in r_snip:
            kept_lines = filter_im_lines([seg.strip() for seg in r_snip.split("|")], cfg=cfg)
            scrubbed_snippet = " | ".join(kept_lines)[:max_snip]
            if not scrubbed_snippet:
                return FilterDecision(
                    keep=False,
                    category="ignored_chitchat",
                    app_key="jingme",
                    reason="All JingMe message lines were chitchat/non-work (dropped).",
                )
        else:
            # Single message / snippet check
            if chitchat_hits > 0 and not has_tech_entity and work_hits < 2:
                return FilterDecision(
                    keep=False,
                    category="ignored_chitchat",
                    app_key="jingme",
                    reason="JingMe casual chitchat blocked (never stored).",
                )

        # Fail-closed gate: in strict_work_only mode, JingMe MUST have positive work evidence!
        # Ambiguous everyday conversations (work_hits == 0 and no tech entity) are NEVER persisted!
        if strict_mode and work_hits == 0 and not has_tech_entity:
            return FilterDecision(
                keep=False,
                category="ignored_chitchat",
                app_key="jingme",
                reason="Strict work-only gate: no clear work signal in JingMe chat (dropped to protect privacy).",
            )

        score = min(100, 40 + work_hits * 18 + (20 if has_tech_entity else 0) + (15 if in_trusted_group else 0))
        todo = _extract_candidate_todo("jingme", r_title, scrubbed_snippet, r_title)
        return FilterDecision(
            keep=True,
            category="work_im",
            app_key="jingme",
            reason="Verified JingMe work thread captured.",
            signal_score=score,
            file_or_channel=r_title,
            redacted_title=r_title,
            redacted_url=r_url,
            redacted_snippet=scrubbed_snippet,
            candidate_todo=todo,
        )

    # 5. Chrome: keep work tabs, drop entertainment/shopping/banking/personal
    if app_key == "chrome":
        host = ""
        if r_url:
            try:
                host = (urlparse(r_url).hostname or "").lower()
            except Exception:
                host = ""
        ignored_domains = [d.lower() for d in flt_cfg.get("chrome_ignored_domains", [])]
        work_domains = [d.lower() for d in flt_cfg.get("chrome_work_domains", [])]
        chitchat_phrases = [k.lower() for k in flt_cfg.get("chitchat_phrases", [])]

        if any(d in low_url or d in host for d in ignored_domains):
            return FilterDecision(
                keep=False,
                category="ignored_chitchat",
                app_key="chrome",
                reason="Chrome non-work or banking domain skipped.",
            )

        is_work_domain = any(d in host or d in low_url for d in work_domains)
        if not is_work_domain and work_hits == 0 and not has_tech_entity:
            return FilterDecision(
                keep=False,
                category="ignored_noise",
                app_key="chrome",
                reason="Chrome tab lacks work domain or work signals.",
            )
        if not is_work_domain and any(p in low_title for p in chitchat_phrases):
            return FilterDecision(
                keep=False,
                category="ignored_chitchat",
                app_key="chrome",
                reason="Chrome casual/personal tab skipped.",
            )

        score = min(100, (55 if is_work_domain else 25) + work_hits * 12)
        todo = _extract_candidate_todo("chrome", r_title, r_snip, r_url or r_title)
        return FilterDecision(
            keep=True,
            category="work_web",
            app_key="chrome",
            reason="Chrome work tab captured.",
            signal_score=score,
            project=host,
            file_or_channel=r_title,
            redacted_title=r_title,
            redacted_url=r_url,
            redacted_snippet=r_snip,
            candidate_todo=todo,
        )

    # 6. IntelliJ IDEA
    if app_key == "intellij":
        proj, fname = _extract_intellij_meta(r_title)
        score = min(100, 65 + work_hits * 10)
        todo = _extract_candidate_todo("intellij", r_title, r_snip, f"{proj}/{fname}".strip("/"))
        return FilterDecision(
            keep=True,
            category="work_ide",
            app_key="intellij",
            reason="IntelliJ IDEA coding context captured.",
            signal_score=score,
            project=proj,
            file_or_channel=fname,
            redacted_title=r_title,
            redacted_url=r_url,
            redacted_snippet=r_snip,
            candidate_todo=todo,
        )

    # 7. JoyCode & Antigravity (AI harnesses — cross-harness shared learning!)
    if app_key in ("joycode", "antigravity"):
        proj, fname = _extract_intellij_meta(r_title)
        score = min(100, 70 + work_hits * 10)
        todo = _extract_candidate_todo(app_key, r_title, r_snip, r_title)
        return FilterDecision(
            keep=True,
            category="work_ai",
            app_key=app_key,
            reason=f"{app_key} AI harness session context captured.",
            signal_score=score,
            project=proj,
            file_or_channel=fname or r_title,
            redacted_title=r_title,
            redacted_url=r_url,
            redacted_snippet=r_snip,
            candidate_todo=todo,
        )

    return FilterDecision(
        keep=True,
        category="work_other",
        app_key=app_key,
        reason="Monitored work app captured.",
        signal_score=40 + work_hits * 10,
        redacted_title=r_title,
        redacted_url=r_url,
        redacted_snippet=r_snip,
    )
