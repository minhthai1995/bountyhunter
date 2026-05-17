#!/usr/bin/env python3
"""
Tenstorrent bounty watcher.

Watches tenstorrent/tt-metal and tenstorrent/tt-mlir for new issues with
label "bounty" and notifies on terminal when fresh ones appear.

Mid-2026: Tenstorrent is the largest remaining bounty pipeline ($500-$3000
per drop) on Algora-comparable terms. All 20 currently open are assigned —
the goal of this watcher is to catch NEW drops within minutes so we can
/attempt before others.

Usage:
    python3 scripts/tt_bounty_watcher.py            # run once
    python3 scripts/tt_bounty_watcher.py --notify   # also macOS notification

Cron (every 15 min):
    */15 * * * * cd /Users/thainguyen/Working/AI_Business/KiemTienClaudeCodeOnline && /usr/bin/env python3 scripts/tt_bounty_watcher.py --notify >> logs/tt_watcher.log 2>&1

Requires: gh CLI authenticated.
"""

import argparse
import datetime as dt
import json
import shutil
import subprocess
import sys
from pathlib import Path

REPOS = ["tenstorrent/tt-metal", "tenstorrent/tt-mlir"]
STATE_FILE = Path.home() / ".tt_bounty_watcher_state.json"


def gh_list_bounty_issues(repo: str) -> list[dict]:
    """Return open issues in `repo` with label 'bounty'."""
    cmd = [
        "gh", "issue", "list",
        "--repo", repo,
        "--label", "bounty",
        "--state", "open",
        "--limit", "100",
        "--json", "number,title,url,labels,assignees,createdAt,updatedAt",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        print(f"[error] gh failed for {repo}: {result.stderr.strip()}", file=sys.stderr)
        return []
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as e:
        print(f"[error] json parse for {repo}: {e}", file=sys.stderr)
        return []


def load_state() -> dict:
    if not STATE_FILE.exists():
        return {"seen": {}}
    try:
        return json.loads(STATE_FILE.read_text())
    except (json.JSONDecodeError, OSError):
        return {"seen": {}}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2))


def extract_payout(labels: list[dict]) -> str | None:
    """Tenstorrent labels payouts like '$2000' or '$3k'."""
    for label in labels:
        name = label.get("name", "")
        if name.startswith("$"):
            return name
    return None


def macos_notify(title: str, message: str) -> None:
    if not shutil.which("osascript"):
        return
    safe_title = title.replace('"', "'")
    safe_msg = message.replace('"', "'")
    subprocess.run(
        ["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}" sound name "Glass"'],
        check=False,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Tenstorrent bounty watcher")
    parser.add_argument("--notify", action="store_true", help="Send macOS notifications for new bounties")
    parser.add_argument("--all", action="store_true", help="Print all current open bounties, not just new ones")
    args = parser.parse_args()

    state = load_state()
    seen: dict[str, dict] = state.get("seen", {})
    now = dt.datetime.now(dt.timezone.utc).isoformat()

    new_count = 0
    for repo in REPOS:
        issues = gh_list_bounty_issues(repo)
        for issue in issues:
            key = f"{repo}#{issue['number']}"
            if key not in seen:
                payout = extract_payout(issue.get("labels", []))
                assignees = [a.get("login", "?") for a in issue.get("assignees", [])]
                unclaimed = not assignees
                badge = "🔔 NEW UNCLAIMED" if unclaimed else "🔔 NEW (already assigned)"
                msg = f"{badge} {payout or '$?'} — {repo}#{issue['number']} — {issue['title']}"
                print(msg)
                print(f"  → {issue['url']}")
                if assignees:
                    print(f"  assignees: {', '.join(assignees)}")
                if args.notify and unclaimed:
                    macos_notify(f"TT Bounty {payout or ''}", f"{repo}#{issue['number']}: {issue['title'][:80]}")
                new_count += 1
                seen[key] = {
                    "first_seen": now,
                    "payout": payout,
                    "title": issue["title"],
                    "url": issue["url"],
                    "first_assignees": assignees,
                }
            elif args.all:
                payout = extract_payout(issue.get("labels", []))
                print(f"  (seen) {payout or '$?'} — {repo}#{issue['number']} — {issue['title']}")

    state["seen"] = seen
    state["last_run"] = now
    save_state(state)

    if new_count == 0 and not args.all:
        print(f"[{now}] no new bounties across {len(REPOS)} repos")

    return 0


if __name__ == "__main__":
    sys.exit(main())
