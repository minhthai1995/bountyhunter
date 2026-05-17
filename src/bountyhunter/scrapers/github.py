import logging
import re
import time
from collections.abc import Iterator
from datetime import datetime
from typing import Any

import httpx

from ..models import Bounty, BountyStatus, Platform
from .base import BaseScraper

log = logging.getLogger(__name__)

GITHUB_SEARCH_URL = "https://api.github.com/search/issues"

# Matches: $500, $1,500, $1.5k, $2K, $1.2m
_MONEY_RE = re.compile(
    r"\$\s*(\d{1,3}(?:[,\d]{0,12})?(?:\.\d{1,2})?)\s*([kKmM])?",
)

# Disqualifying suffix right after a $ amount (pricing, not a bounty payout)
_PRICING_SUFFIX_RE = re.compile(
    r"\s*(?:/\s*(?:mo|month|yr|year|day|week|hr|hour)\b|"
    r"per\s+(?:month|year|day|week|hour)\b)",
    re.I,
)

# HARD: always-reject markers (subscription/pricing); kill amount unconditionally
_HARD_REJECT_WORDS = (
    "/mo", "/yr", "monthly", "annually",
    "subscription", "pro plan", "free plan", "pricing",
)
# SOFT: reject unless an even stronger bounty signal overrides; e.g. donation tiers
_SOFT_REJECT_WORDS = (
    "patron tier", "backer tier", "sponsor tier", "supporter tier",
    "donation tier", "membership tier",
)

# Words near a $ amount that confirm it IS a bounty payout
_BOUNTY_CTX_WORDS = (
    "bounty", "reward", "payout", "prize", "paid",
    "pays ", "compensation", "award", "earn",
)

# Title patterns that strongly indicate a bounty (e.g. "[Bounty $500]")
_BOUNTY_TITLE_RE = re.compile(r"\[\s*bounty\b", re.I)

# Real bounty-platform URLs (vs just mentions of the platform name)
_BOUNTY_URL_RE = re.compile(
    r"(?:algora\.io|console\.algora\.io)/(?:bounties|org/[^/\s]+/bounty)"
    r"|polar\.sh/[^/\s]+/[^/\s]+/issues/\d+"
    r"|opencollective\.com/[^/\s]+/(?:projects|bounty)"
    r"|gitcoin\.co/issue/",
    re.I,
)


def _amount_from_match(m: re.Match) -> float:
    num_str = m.group(1).replace(",", "")
    try:
        num = float(num_str)
    except ValueError:
        return 0.0
    suffix = (m.group(2) or "").lower()
    if suffix == "k":
        num *= 1_000
    elif suffix == "m":
        num *= 1_000_000
    if not (10 <= num <= 1_000_000):
        return 0.0
    return num


def parse_payout_usd(
    text: str,
    *,
    require_context: bool = False,
    apply_soft_reject: bool = True,
) -> float:
    """Extract the largest dollar amount that looks like a bounty payout.

    require_context: only accept amounts near bounty keywords (reward/paid/etc.).
    apply_soft_reject: also reject amounts near donation-tier wording.
    """
    if not text:
        return 0.0
    text_lower = text.lower()
    best = 0.0
    for m in _MONEY_RE.finditer(text):
        num = _amount_from_match(m)
        if num <= 0:
            continue
        # HARD: immediately followed by a per-time suffix → pricing, reject
        tail = text[m.end():m.end() + 20]
        if _PRICING_SUFFIX_RE.match(tail):
            continue
        start = max(0, m.start() - 60)
        end = min(len(text), m.end() + 60)
        ctx = text_lower[start:end]
        # HARD reject — subscription/pricing markers
        if any(w in ctx for w in _HARD_REJECT_WORDS):
            continue
        # SOFT reject — donation-tier wording (skippable on label-trusted path)
        if apply_soft_reject and any(w in ctx for w in _SOFT_REJECT_WORDS):
            continue
        if require_context:
            if not any(w in ctx for w in _BOUNTY_CTX_WORDS):
                continue
        if num > best:
            best = num
    return best


def _has_bounty_label(labels: list[dict]) -> bool:
    for lbl in labels:
        name = (lbl.get("name") or "").lower()
        if "bounty" in name or "💰" in name or "💸" in name:
            return True
    return False


def detect_payout(title: str, body: str, labels: list[dict]) -> float:
    """Decide payout for an issue using bounty-context heuristics.

    Order:
      1. [Bounty $X] in title           → trust title amount
      2. Bounty label present           → title amount, else body amount (loose)
      3. Real bounty-platform URL in body → body amount near that URL
      4. Otherwise require explicit bounty context near the $ amount
    """
    body = body or ""
    title = title or ""

    # 1. Title prefix like "[Bounty $500]"
    if _BOUNTY_TITLE_RE.search(title):
        amt = parse_payout_usd(title)
        if amt > 0:
            return amt

    # 2. Issue has bounty label — trust it; ignore soft donation-tier reject
    if _has_bounty_label(labels):
        return (
            parse_payout_usd(title, apply_soft_reject=False)
            or parse_payout_usd(body, apply_soft_reject=False)
        )

    # 3. Body links to a real bounty page on Algora/Polar/OC/Gitcoin
    url_match = _BOUNTY_URL_RE.search(body)
    if url_match:
        # Search a 200-char window around the URL for the $ amount
        s = max(0, url_match.start() - 100)
        e = min(len(body), url_match.end() + 100)
        amt = parse_payout_usd(body[s:e])
        if amt > 0:
            return amt
        # Otherwise fall back to context-required parse on full body
        return parse_payout_usd(body, require_context=True)

    # 4. No strong signal — require explicit bounty context near $ amount
    return parse_payout_usd(title, require_context=True) or parse_payout_usd(body, require_context=True)


def extract_skills(labels: list[dict[str, Any]], body: str) -> list[str]:
    skills = set()
    for lbl in labels:
        name = lbl.get("name", "").lower()
        # Language/skill labels typically don't include "bounty"
        if "bounty" in name or "$" in name:
            continue
        # Common skill labels
        if name in {
            "python", "javascript", "typescript", "rust", "go", "java", "c++",
            "ruby", "php", "react", "vue", "svelte", "nextjs", "django",
            "fastapi", "flask", "express", "node", "docker", "kubernetes",
            "sql", "postgres", "mysql", "mongodb", "redis", "graphql",
            "frontend", "backend", "fullstack", "ml", "ai", "data",
        }:
            skills.add(name)
    return sorted(skills)


class GitHubScraper(BaseScraper):
    name = "github"

    DEFAULT_QUERIES = [
        'label:bounty is:issue is:open',
        'label:"💰 bounty" is:issue is:open',
        'label:"💰 Bounty" is:issue is:open',
        'label:"bounty 💰" is:issue is:open',
        'algora.io in:body is:issue is:open',
    ]

    def __init__(self, token: str | None = None, queries: list[str] | None = None):
        self.token = token
        self.queries = queries or self.DEFAULT_QUERIES
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.client = httpx.Client(headers=headers, timeout=30.0)

    def _search(self, query: str, per_page: int = 50, max_pages: int = 4) -> Iterator[dict]:
        for page in range(1, max_pages + 1):
            r = self.client.get(
                GITHUB_SEARCH_URL,
                params={"q": query, "per_page": per_page, "page": page, "sort": "created", "order": "desc"},
            )
            if r.status_code == 403:
                reset = r.headers.get("X-RateLimit-Reset")
                wait = max(int(reset) - int(time.time()), 30) if reset else 60
                log.warning(f"GitHub rate limited; sleeping {wait}s")
                time.sleep(wait)
                continue
            r.raise_for_status()
            data = r.json()
            items = data.get("items", [])
            if not items:
                break
            yield from items
            if len(items) < per_page:
                break
            # Polite delay between pages
            time.sleep(1.0)

    def fetch(self) -> Iterator[Bounty]:
        seen: set[str] = set()
        for query in self.queries:
            log.info(f"GitHub search: {query}")
            try:
                for item in self._search(query):
                    issue_url = item["html_url"]
                    if issue_url in seen:
                        continue
                    seen.add(issue_url)
                    bounty = self._to_bounty(item)
                    if bounty and bounty.payout_usd >= 10:
                        yield bounty
            except httpx.HTTPError as e:
                log.error(f"GitHub search failed for {query!r}: {e}")
                continue

    def _to_bounty(self, item: dict) -> Bounty | None:
        title = item.get("title", "")
        body = item.get("body") or ""
        labels = item.get("labels", [])
        payout = detect_payout(title, body, labels)
        if payout < 10:
            return None
        issue_url = item["html_url"]
        # Repo URL: strip /issues/N from the end
        repo_url = re.sub(r"/issues/\d+$", "", issue_url)
        # Native id: owner/repo#number
        m = re.match(r"https://github\.com/([^/]+/[^/]+)/issues/(\d+)", issue_url)
        native_id = f"{m.group(1)}#{m.group(2)}" if m else str(item["id"])
        posted_at = None
        if ca := item.get("created_at"):
            try:
                posted_at = datetime.fromisoformat(ca.replace("Z", "+00:00"))
            except ValueError:
                pass
        status = BountyStatus.OPEN if item.get("state") == "open" else BountyStatus.CLOSED
        # Heuristic: if assignee exists, likely claimed
        if item.get("assignee") and status == BountyStatus.OPEN:
            status = BountyStatus.CLAIMED
        return Bounty(
            id=f"github:{native_id}",
            platform=Platform.GITHUB,
            native_id=native_id,
            title=title,
            description=body[:5000],
            payout_usd=payout,
            url=issue_url,
            repo_url=repo_url,
            issue_url=issue_url,
            skills=extract_skills(labels, body),
            posted_at=posted_at,
            status=status,
            raw={
                "number": item.get("number"),
                "comments": item.get("comments"),
                "labels": [lbl.get("name") for lbl in labels],
                "user": item.get("user", {}).get("login"),
            },
        )

    def close(self) -> None:
        self.client.close()
