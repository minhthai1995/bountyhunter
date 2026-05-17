# Contributing

Contributions are welcome.

## Development Setup

```bash
git clone https://github.com/minhthai1995/bountyhunter.git
cd bountyhunter
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e .
cp .env.example .env              # fill in ANTHROPIC_API_KEY, GITHUB_TOKEN
cp config.example.toml config.toml
bountyhunter --help
```

## Issues

Bugs and feature requests go to GitHub Issues. For security problems, see
[`SECURITY.md`](SECURITY.md).

Include in bug reports: Python version, the exact command, full traceback
(sanitize tokens first).

## Code Style

Follow PEP 8. If `black` and `ruff` are configured in `pyproject.toml`, run
them before submitting:

```bash
black src scripts
ruff check src scripts
```

Otherwise match the surrounding code.

## Adding a New Scraper

Scrapers live in `src/bountyhunter/scrapers/`.

1. Create `src/bountyhunter/scrapers/myplatform.py`.
2. Subclass `BaseScraper` from `src/bountyhunter/scrapers/base.py`.
3. Implement `fetch()` so it returns `Iterator[Bounty]`
   (`Bounty` is defined in `src/bountyhunter/models.py`).
4. Register the class in `src/bountyhunter/scrapers/__init__.py`.
5. Note the platform and any required credentials in `README.md`.

Handle network failures, rate limits, and partial HTML gracefully. Prefer
official APIs over HTML scraping when available.

## Pull Requests

- Branch from `main`
- One logical change per PR
- Describe what you tested manually
