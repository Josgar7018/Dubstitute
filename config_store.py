"""
config_store.py -- tiny local settings file for things a user might want to
enter once from the browser instead of exporting an environment variable
every time (currently: an OpenAI API key).

Deliberately dumb and dependency-free (stdlib json only) since this is a
local, single-user app: local_config.json lives next to the other project
files, plain text, readable/writable only by whoever has access to this
folder already (same trust boundary as the rest of the app's on-disk state
-- piper_voices/, cloned_voice/, web_jobs/).

An environment variable always wins over anything saved here, so scripting/
CLI use (`OPENAI_API_KEY=... python3 redub.py ...`) keeps working exactly
as before without needing to touch this file at all.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parent / "local_config.json"


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def save_config(updates: dict) -> None:
    cfg = load_config()
    cfg.update(updates)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def clear_key(key: str) -> None:
    cfg = load_config()
    if key in cfg:
        del cfg[key]
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def get_openai_api_key() -> str | None:
    """Env var first (so scripted/CLI use is unaffected), then whatever was
    saved from the browser."""
    return os.environ.get("OPENAI_API_KEY") or load_config().get("openai_api_key") or None


def has_saved_openai_api_key() -> bool:
    return bool(load_config().get("openai_api_key"))
