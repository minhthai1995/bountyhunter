"""
Algora bounty scraper (HTML).

Algora's public JSON API (/api/orgs/<org>/bounties) broke mid-2025 and now
requires auth. The /<org>/bounties pages still render the full open-bounty
inventory in initial HTML (Phoenix LiveView dehydration), so we scrape DOM.

This scraper stays pure-HTTP on purpose: no `gh` CLI calls for label/gating
enrichment. That detection belongs in the scorer/drafter layer — shelling out
to `gh` per bounty inside `bountyhunter daemon` would be slow and unreliable.

See scripts/algora_watcher.py for the standalone version that adds gh-based
gating + macOS notifications.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator

import httpx
from bs4 import BeautifulSoup, Tag

from ..models import Bounty, BountyStatus, Platform
from .base import BaseScraper

log = logging.getLogger(__name__)

ALGORA_ORG_URL = "https://algora.io/{org}/bounties?status=open"

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

ISSUE_URL_RE = re.compile(
    r"github\.com/([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+)/issues/(\d+)"
)
DOLLAR_RE = re.compile(r"^\s*\$([0-9][0-9,]*)\s*$")

MIN_PAYOUT_USD = 10.0


class AlgoraScraper(BaseScraper):
    """
    Scrape open bounties from each configured Algora org's HTML page.

    The page is a Phoenix LiveView render — every visible bounty appears as
    an anchor to a github.com/<owner>/<repo>/issues/<n> URL, with the $ amount
    rendered as a sibling text node within the same card. We walk up the DOM
    from each issue link to find the dollar amount and a usable title hint.
    """

    name = "algora"

    # 24 curated active orgs — mirrors scripts/algora_watcher.py:DEFAULT_ORGS.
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

    def __init__(self, orgs: list[str] | None = None) -> None:
        self.orgs: list[str] = list(orgs) if orgs else list(self.DEFAULT_ORGS)
        self.client = httpx.Client(
            timeout=30.0,
            follow_redirects=True,
            headers={"User-Agent": UA, "Accept": "text/html,*/*"},
        )

    def fetch(self) -> Iterator[Bounty]:
        for org in self.orgs:
            try:
                yield from self._fetch_org(org)
            except httpx.HTTPError as e:
                log.warning("Algora org %s: fetch failed: %s", org, e)
                continue
            except Exception as e:  # defensive: don't let one org break the pipeline
                log.exception("Algora org %s: unexpected error: %s", org, e)
                continue

    def _fetch_org(self, org: str) -> Iterator[Bounty]:
        url = ALGORA_ORG_URL.format(org=org)
        r = self.client.get(url)
        if r.status_code == 404:
            log.info("Algora org %s: 404, skipping", org)
            return
        r.raise_for_status()
        for parsed in _parse_org_page(r.text):
            if (bounty := self._to_bounty(parsed, org)) is not None:
                yield bounty

    def _to_bounty(self, parsed: dict, org: str) -> Bounty | None:
        payout = parsed.get("payout_usd")
        # Skip cards we can't price or that are too small to bother with.
        if payout is None or payout < MIN_PAYOUT_USD:
            return None

        owner: str = parsed["owner"]
        repo: str = parsed["repo"]
        number: int = parsed["number"]
        issue_url: str = parsed["issue_url"]
        title_hint: str | None = parsed.get("title_hint")

        title = (title_hint or "").strip() or f"{owner}/{repo}#{number}"
        native_id = f"{owner}/{repo}#{number}"

        return Bounty(
            id=f"algora:{native_id}",
            platform=Platform.ALGORA,
            native_id=native_id,
            title=title[:300],
            description="",  # HTML page has no body; scorer/drafter can fetch from GitHub
            payout_usd=float(payout),
            currency="USD",
            url=issue_url,
            repo_url=f"https://github.com/{owner}/{repo}",
            issue_url=issue_url,
            status=BountyStatus.OPEN,
            raw={
                "org": org,
                "owner": owner,
                "repo": repo,
                "number": number,
                "source": "algora_html",
            },
        )

    def close(self) -> None:
        self.client.close()


# --------------------------------------------------------------------------
# Module-level HTML parsing helpers (no scraper state needed → easy to test).
# --------------------------------------------------------------------------

def _parse_org_page(html: str) -> list[dict]:
    """
    Return one dict per unique (owner, repo, number) found on the page:
        {owner, repo, number, issue_url, payout_usd, title_hint}

    payout_usd is an int (USD) when discoverable from the surrounding card,
    else None. title_hint is the anchor text (or a nearby h3/[data-title])
    when present, else None.
    """
    soup = BeautifulSoup(html, "lxml")
    bounties: dict[str, dict] = {}

    for a in soup.find_all("a", href=ISSUE_URL_RE):
        href = a.get("href", "")
        m = ISSUE_URL_RE.search(href)
        if not m:
            continue
        owner, repo, number_str = m.group(1), m.group(2), m.group(3)
        clean_url = f"https://github.com/{owner}/{repo}/issues/{number_str}"

        payout = _find_payout_near(a)
        title_hint = _find_title_near(a)

        if clean_url in bounties:
            existing = bounties[clean_url]
            if existing.get("payout_usd") is None and payout is not None:
                existing["payout_usd"] = payout
            if not existing.get("title_hint") and title_hint:
                existing["title_hint"] = title_hint
            continue

        bounties[clean_url] = {
            "owner": owner,
            "repo": repo,
            "number": int(number_str),
            "issue_url": clean_url,
            "payout_usd": payout,
            "title_hint": title_hint,
        }
    return list(bounties.values())


def _find_payout_near(anchor: Tag) -> int | None:
    """Walk up to 10 ancestors looking for a `$<amount>` text node."""
    node: Tag | None = anchor
    for _ in range(10):
        if node is None or node.parent is None:
            break
        node = node.parent
        for s in node.find_all(string=DOLLAR_RE):
            mm = DOLLAR_RE.match(s)
            if mm:
                try:
                    return int(mm.group(1).replace(",", ""))
                except ValueError:
                    continue
    return None


def _find_title_near(anchor: Tag) -> str | None:
    """
    Prefer a clearly-labeled title in the surrounding card (h3 or [data-title])
    over the raw anchor text. Falls back to anchor text, or None if empty / a
    bare dollar amount.
    """
    # Look up a few ancestors for a richer title element.
    node: Tag | None = anchor
    for _ in range(6):
        if node is None or node.parent is None:
            break
        node = node.parent
        candidate = node.find(["h3", "h2"]) or node.find(attrs={"data-title": True})
        if isinstance(candidate, Tag):
            text = candidate.get("data-title") or candidate.get_text(" ", strip=True)
            text = (text or "").strip()
            if text and not DOLLAR_RE.match(text):
                return text

    text = anchor.get_text(" ", strip=True)
    if not text or DOLLAR_RE.match(text):
        return None
    return text
