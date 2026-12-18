#!/usr/bin/env python3
"""Package SHADOWMIND release archives and generate manifest.json with real SHA-256 checksums."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASE_DIR = ROOT / "release"
VERSION = "1.0.0"

INCLUDE_TOP = [
    "shadowmind",
    "skills",
    "adapters",
    "swift",
    "scripts",
    "install.sh",
    "build-meta.json",
    "AGENTS.md",
    "README.md",
    "LICENSE",
    "pyproject.toml",
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def git_commit() -> str:
    try:
        out = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT), text=True).strip()
        return out
    except Exception:
        return "dev"


def should_skip(p: Path) -> bool:
    parts = set(p.parts)
    if "__pycache__" in parts or ".git" in parts or ".pytest_cache" in parts:
        return True
    if p.suffix in (".pyc", ".pyo", ".db", ".db-wal", ".db-shm"):
        return True
    return False


def main() -> None:
    # Sync universal SKILL.md into all adapter folders first
    master_skill = ROOT / "skills" / "shadowmind" / "SKILL.md"
    for dst in [
        ROOT / "adapters" / "antigravity" / "skills" / "shadowmind" / "SKILL.md",
        ROOT / "adapters" / "joycode" / "skills" / "shadowmind" / "SKILL.md",
        ROOT / "adapters" / "universal" / "skills" / "shadowmind" / "SKILL.md",
    ]:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(master_skill, dst)

    RELEASE_DIR.mkdir(parents=True, exist_ok=True)

    now_ts = int(time.time())
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    commit_sha = git_commit()

    # Write build-meta.json BEFORE archiving so installed copies carry exact buildTimestamp for dual-check updater
    build_meta = {
        "app": "SHADOWMIND",
        "version": VERSION,
        "buildTimestamp": now_ts,
        "buildTimeISO": now_iso,
        "commit": commit_sha,
    }
    (ROOT / "build-meta.json").write_text(json.dumps(build_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 1. Full macOS / Universal source & plugin bundle (.tar.gz)
    tar_path = RELEASE_DIR / f"SHADOWMIND-{VERSION}-macOS.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        for item in INCLUDE_TOP:
            src = ROOT / item
            if not src.exists():
                continue
            if src.is_file():
                tf.add(src, arcname=f"SHADOWMIND-{VERSION}/{item}")
            else:
                for p in sorted(src.rglob("*")):
                    if p.is_file() and not should_skip(p):
                        rel = p.relative_to(ROOT)
                        tf.add(p, arcname=f"SHADOWMIND-{VERSION}/{rel}")

    # 2. Standalone Skill + Adapter Pack (.zip) for quick JoyCode / Antigravity import
    skill_zip = RELEASE_DIR / f"SHADOWMIND-SkillPack-{VERSION}.zip"
    with zipfile.ZipFile(skill_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for folder in ("skills", "adapters"):
            for p in sorted((ROOT / folder).rglob("*")):
                if p.is_file() and not should_skip(p):
                    zf.write(p, arcname=str(p.relative_to(ROOT)))
        for f in ("AGENTS.md", "README.md"):
            fp = ROOT / f
            if fp.exists():
                zf.write(fp, arcname=f)

    # 3. Copy Install-macOS.command into release & mirror all tiny (<100KB) assets into docs/downloads/ for zero-404 GitHub Pages CDN serving
    cmd_dst = RELEASE_DIR / "Install-macOS.command"
    shutil.copy2(ROOT / "scripts" / "Install-macOS.command", cmd_dst)
    os.chmod(cmd_dst, 0o755)

    docs_dl_dir = ROOT / "docs" / "downloads"
    docs_dl_dir.mkdir(parents=True, exist_ok=True)
    for asset in (tar_path, skill_zip, cmd_dst):
        shutil.copy2(asset, docs_dl_dir / asset.name)

    # 4. Generate manifest.json (Drive IDs filled optionally via release/drive-ids.json)
    drive_map = {}
    drive_map_file = RELEASE_DIR / "drive-ids.json"
    if drive_map_file.exists():
        drive_map = json.loads(drive_map_file.read_text(encoding="utf-8"))

    drive_folder_id = drive_map.get("folder_id", "")

    def pkg_entry(key: str, path: Path) -> dict:
        fid = drive_map.get(key, "")
        pages_url = f"https://zhifuxue.github.io/SHADOWMIND/downloads/{path.name}"
        raw_url = f"https://raw.githubusercontent.com/ZhifuXue/SHADOWMIND/main/docs/downloads/{path.name}"
        return {
            "name": path.name,
            "fileId": fid,
            "url": pages_url,
            "githubUrl": raw_url,
            "driveDownloadUrl": f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t" if fid else "",
            "driveViewUrl": f"https://drive.google.com/file/d/{fid}/view" if fid else "",
            "sizeBytes": path.stat().st_size,
            "sha256": sha256_file(path),
        }

    manifest = {
        "app": "SHADOWMIND",
        "version": VERSION,
        "buildTimestamp": now_ts,
        "buildTimeISO": now_iso,
        "commit": commit_sha,
        "portalUrl": "https://zhifuxue.github.io/SHADOWMIND/",
        "githubUrl": "https://github.com/ZhifuXue/SHADOWMIND",
        "driveFolderUrl": f"https://drive.google.com/drive/folders/{drive_folder_id}" if drive_folder_id else "",
        "preserveUserData": True,
        "notes": "零依赖纯 Python + 原生 Swift 无障碍桥接；默认拒绝非工作聊天（严禁保存微信/京Me闲聊及私人隐私）；本地 SQLite 上限 <20MB 自动裁剪；每日 09:15 晨间工作梳理与 18:45 晚间 TODO 复盘蒸馏；检测到新版本自动弹出 macOS 原生升级确认窗；内置 L0→L3 渐进接管。",
        "packages": {
            "macos-bundle": pkg_entry("macos-bundle", tar_path),
            "skill-pack": pkg_entry("skill-pack", skill_zip),
            "macos-installer-script": pkg_entry("macos-installer-script", cmd_dst),
        },
    }

    manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    for out in (ROOT / "release-manifest.json", ROOT / "portal" / "manifest.json", ROOT / "docs" / "manifest.json"):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(manifest_text, encoding="utf-8")

    # Sync install.sh into portal/ and docs/
    for dst in (ROOT / "portal" / "install.sh", ROOT / "docs" / "install.sh"):
        shutil.copy2(ROOT / "install.sh", dst)
        os.chmod(dst, 0o755)

    print("Packaged successfully:")
    for k, v in manifest["packages"].items():
        print(f"  - {k}: {v['name']} ({v['sizeBytes']} bytes) sha256={v['sha256'][:16]}...")


if __name__ == "__main__":
    main()
