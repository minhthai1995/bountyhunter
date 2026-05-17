import os
import tomllib
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv()

DEFAULT_CONFIG_PATH = Path("config.toml")
DEFAULT_EXAMPLE_PATH = Path("config.example.toml")


def load_config(path: Path | None = None) -> dict[str, Any]:
    cfg_path = path or DEFAULT_CONFIG_PATH
    if not cfg_path.exists():
        cfg_path = DEFAULT_EXAMPLE_PATH
    with cfg_path.open("rb") as f:
        return tomllib.load(f)


def env(key: str, default: str | None = None) -> str | None:
    return os.environ.get(key, default)


def require_env(key: str) -> str:
    val = os.environ.get(key)
    if not val:
        raise RuntimeError(f"Missing required env var: {key}")
    return val
