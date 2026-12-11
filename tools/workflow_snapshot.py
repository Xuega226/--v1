"""Save explicitly selected task inputs without touching existing changes."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parent.parent
PRIVATE_PARTS = {
    ".git", ".harness", ".venv", "node_modules", ".codex_backups",
    "agent_sessions", "qq_sessions", "wechat_sessions", "agent_workspace",
    "qq_workspace", "wechat_workspace",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", required=True)
    parser.add_argument("--files", nargs="+", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", args.task):
        parser.error("Task ID must contain only letters, digits, underscores or hyphens")

    selected = []
    for name in args.files:
        path = (ROOT / name).resolve()
        try:
            relative = path.relative_to(ROOT)
        except ValueError:
            parser.error("Snapshot inputs must stay inside the project")
        parts = [part.lower() for part in relative.parts]
        if any(part in PRIVATE_PARTS or part.startswith(".env") for part in parts):
            parser.error("Private/runtime paths cannot be snapshot inputs")
        if path.exists() and not path.is_file():
            parser.error("Specify individual files, not directories")
        if path.is_file() and path.stat().st_size > 5 * 1024 * 1024:
            parser.error("Snapshot inputs must be smaller than 5 MiB")
        selected.append((path, relative))

    def git(*command):
        return subprocess.run(
            ["git", *command], cwd=ROOT, check=True,
            capture_output=True, encoding="utf-8", errors="replace",
        ).stdout.rstrip()

    head = git("rev-parse", "HEAD")
    status = git("status", "--short", "--untracked-files=normal")
    run_root = ROOT / ".harness" / "runs"
    if not run_root.resolve().is_relative_to(ROOT):
        parser.error("Snapshot output must stay inside the project")
    output = run_root / args.task / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    if not output.resolve().is_relative_to(ROOT):
        parser.error("Snapshot output must stay inside the project")
    output.mkdir(parents=True, exist_ok=False)
    entries = []
    for path, relative in selected:
        entry = {"path": relative.as_posix(), "exists": path.exists()}
        if path.exists():
            data = path.read_bytes()
            destination = output / "files" / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            entry["sha256"] = hashlib.sha256(data).hexdigest()
        entries.append(entry)
    manifest = {
        "task": args.task, "workspace": str(ROOT), "head": head,
        "created_utc": datetime.now(timezone.utc).isoformat(), "files": entries,
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (output / "git-status.txt").write_text(status + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
