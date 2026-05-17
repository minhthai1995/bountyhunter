#!/usr/bin/env python3
"""
Algora bounty watcher (HTML scrape).

Algora's public API broke mid-2025. The /<org>/bounties pages still render
the full open-bounty inventory in initial HTML (Phoenix LiveView dehydration),
so we scrape from there.

For every configured org, we:
  1. GET https://algora.io/<org>/bounties?status=open
  2. Extract pairs of (github_issue_url, $amount) from the rendered DOM
  3. For NEW bounties (not in state file), query the GitHub issue via gh CLI
     to enrich with assignees + label-based gating (interview, blocked, etc.)
  4. Notify on terminal (and macOS, with --notify) for unclaimed, ungated drops

Usage:
    python3 scripts/algora_watcher.py            # run once
    python3 scripts/algora_watcher.py --notify   # also macOS notification
    python3 scripts/algora_watcher.py --all      # print all current bounties
    python3 scripts/algora_watcher.py --orgs archestra-ai,maybe-finance  # subset

Cron (every 10 min):
    */10 * * * * cd /Users/thainguyen/Working/AI_Business/KiemTienClaudeCodeOnline && /usr/bin/env python3 scripts/algora_watcher.py --notify >> logs/algora_watcher.log 2>&1

Requires: gh CLI authenticated, beautifulsoup4, lxml, httpx (or urllib fallback).
"""

import argparse
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Iterable

from bs4 import BeautifulSoup

STATE_FILE = Path.home() / ".algora_watcher_state.json"

# Curated active orgs. Expand as you discover new ones on algora.io/bounties
# or the org's public bounty board.
DEFAULT_ORGS: list[str] = [
    "archestra-ai",
    "twentyhq",
    "calcom",
    "triggerdotdev",
    "documenso",
    "maybe-finance",
    "trieve-ai",
    "hyperdxio",
    "remotion-dev",
    "tldraw",
    "novuhq",
    "windmill-labs",
    "appsmithorg",
    "directus",
    "refinedev",
    "frigate-nvr",
    "mintlify",
    "tooljet",
    "highlight-run",
    "vendure-ecommerce",
    "discordjs",
    "trpc",
    "openblocks-dev",
    "latitude-dev",
]

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"

# Substring markers that, if found anywhere in a GitHub label's name,
# mark the issue as not-actually-open-to-claim.
GATING_LABEL_SUBSTRINGS = (
    "reserved", "interview",
    "in progress", "in-progress", "wip",
    "do not work", "do-not-work", "do not claim", "do-not-claim",
    "claimed", "assigned",
    "blocked by", "blocked-by",
    "needs spec", "needs-spec",
)

GATING_TITLE_PATTERNS = [
    re.compile(r"^\s*[\[\(]?\s*(reserved|interview only|se interview|gated)\b", re.I),
    re.compile(r"\b(do not (claim|work)|reserved for (interview|se))\b", re.I),
]

ISSUE_URL_RE = re.compile(
    r"github\.com/([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+)/issues/(\d+)"
)
DOLLAR_RE = re.compile(r"^\s*\$([0-9][0-9,]*)\s*$")


def http_get(url: str, timeout: float = 30.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def parse_org_page(html: str) -> list[dict]:
    """
    Return a list of {owner, repo, number, issue_url, payout_usd, title_hint}
    for every (issue link, $ amount) pair found on the page.
    """
    soup = BeautifulSoup(html, "lxml")
    bounties: dict[str, dict] = {}
    for a in soup.find_all("a", href=ISSUE_URL_RE):
        href = a.get("href", "")
        m = ISSUE_URL_RE.search(href)
        if not m:
            continue
        owner, repo, number = m.group(1), m.group(2), m.group(3)
        clean_url = f"https://github.com/{owner}/{repo}/issues/{number}"
        # walk up to find the $ amount in the card
        payout = None
        node = a
        for _ in range(10):
            if node.parent is None:
                break
            node = node.parent
            for s in node.find_all(string=DOLLAR_RE):
                mm = DOLLAR_RE.match(s)
                if mm:
                    try:
                        payout = int(mm.group(1).replace(",", ""))
                        break
                    except ValueError:
                        pass
            if payout is not None:
                break

        title_hint = a.get_text(" ", strip=True) or None
        if title_hint and DOLLAR_RE.match(title_hint):
            title_hint = None
        key = clean_url
        if key in bounties:
            # keep the entry that has a payout / a better title
            if bounties[key].get("payout_usd") is None and payout is not None:
                bounties[key]["payout_usd"] = payout
            if not bounties[key].get("title_hint") and title_hint:
                bounties[key]["title_hint"] = title_hint
            continue
        bounties[key] = {
            "owner": owner,
            "repo": repo,
            "number": int(number),
            "issue_url": clean_url,
            "payout_usd": payout,
            "title_hint": title_hint,
        }
    return list(bounties.values())


def gh_issue_details(owner: str, repo: str, number: int) -> dict | None:
    """Query the GitHub issue via gh CLI. Returns None on failure."""
    cmd = [
        "gh", "api",
        f"repos/{owner}/{repo}/issues/{number}",
        "--jq",
        "{title, state, labels: [.labels[].name], assignees: [.assignees[].login], "
        "created_at, updated_at, html_url}",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return None


def is_gated(details: dict) -> tuple[bool, str | None]:
    """Detect interview-locks / reserved status from GitHub labels + title."""
    if not details:
        return False, None
    labels_lc = [(l or "").lower() for l in details.get("labels", [])]
    for lbl in labels_lc:
        for marker in GATING_LABEL_SUBSTRINGS:
            if marker in lbl:
                return True, f"label:{lbl}"
    title = details.get("title", "") or ""
    for pat in GATING_TITLE_PATTERNS:
        if pat.search(title):
            return True, f"title:{pat.pattern}"
    return False, None


def load_state() -> dict:
    if not STATE_FILE.exists():
        return {"seen": {}}
    try:
        return json.loads(STATE_FILE.read_text())
    except (json.JSONDecodeError, OSError):
        return {"seen": {}}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2))


def macos_notify(title: str, message: str) -> None:
    if not shutil.which("osascript"):
        return
    safe_title = title.replace('"', "'")
    safe_msg = message.replace('"', "'")
    subprocess.run(
        ["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}" sound name "Glass"'],
        check=False,
    )


def fmt_payout(p: int | None) -> str:
    return f"${p:,}" if p else "$?"


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Algora bounty watcher (HTML scrape)")
    parser.add_argument("--notify", action="store_true", help="Send macOS notifications for new unclaimed bounties")
    parser.add_argument("--all", action="store_true", help="Print every bounty seen, not just new ones")
    parser.add_argument("--orgs", help="Comma-separated org slugs (overrides DEFAULT_ORGS)")
    parser.add_argument("--no-enrich", action="store_true", help="Skip GitHub gh-API enrichment (faster but no gating detection)")
    parser.add_argument("--min-payout", type=int, default=0, help="Skip bounties below this USD amount")
    args = parser.parse_args(list(argv) if argv is not None else None)

    orgs = [o.strip() for o in args.orgs.split(",")] if args.orgs else DEFAULT_ORGS
    state = load_state()
    seen: dict[str, dict] = state.get("seen", {})
    now = dt.datetime.now(dt.timezone.utc).isoformat()

    new_count = 0
    total_count = 0
    for org in orgs:
        url = f"https://algora.io/{org}/bounties?status=open"
        try:
            html = http_get(url)
        except Exception as e:
            print(f"[warn] {org}: fetch failed: {e}", file=sys.stderr)
            continue
        bounties = parse_org_page(html)
        if not bounties:
            continue
        for b in bounties:
            total_count += 1
            key = b["issue_url"]
            payout = b.get("payout_usd")
            if payout is not None and payout < args.min_payout:
                continue
            is_new = key not in seen
            if not is_new and not args.all:
                continue

            details = None if args.no_enrich else gh_issue_details(b["owner"], b["repo"], b["number"])
            gated, gate_reason = is_gated(details) if details else (False, None)
            assignees = (details or {}).get("assignees") or []
            title = (details or {}).get("title") or b.get("title_hint") or "(title unknown)"
            unclaimed = not assignees and not gated

            if is_new:
                if unclaimed:
                    badge = "🔔 NEW UNCLAIMED"
                elif gated:
                    badge = f"🔒 NEW (gated: {gate_reason})"
                else:
                    badge = f"🔔 NEW (assigned: {', '.join(assignees)})"
            else:
                badge = "      (seen)"

            print(f"{badge} {fmt_payout(payout)} — {org} — {b['owner']}/{b['repo']}#{b['number']}")
            print(f"  {title[:140]}")
            print(f"  → {b['issue_url']}")

            if is_new:
                new_count += 1
                if args.notify and unclaimed:
                    macos_notify(
                        f"Algora {fmt_payout(payout)} unclaimed",
                        f"{org} {b['owner']}/{b['repo']}#{b['number']}: {title[:80]}",
                    )
                seen[key] = {
                    "first_seen": now,
                    "org": org,
                    "owner": b["owner"],
                    "repo": b["repo"],
                    "number": b["number"],
                    "payout_usd": payout,
                    "title": title[:200],
                    "first_assignees": assignees,
                    "first_gated": gated,
                    "first_gate_reason": gate_reason,
                }

    state["seen"] = seen
    state["last_run"] = now
    save_state(state)

    if new_count == 0 and not args.all:
        print(f"[{now}] no new bounties across {len(orgs)} orgs ({total_count} total visible)")
    else:
        print(f"[{now}] {new_count} new / {total_count} total across {len(orgs)} orgs")

    return 0


if __name__ == "__main__":
    sys.exit(main())
