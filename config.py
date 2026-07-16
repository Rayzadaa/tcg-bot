"""Loads config from env vars (cloud) or config.json (local PC).

Env vars take priority: BOT_TOKEN, TIMEZONE (optional, default Asia/Singapore).
"""
import json
import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

CONFIG_PATH = Path(__file__).parent / "config.json"

TOKEN_PLACEHOLDER = "PASTE-YOUR-BOT-TOKEN-HERE"

DEFAULT_CONFIG = {
    "bot_token": TOKEN_PLACEHOLDER,
    "timezone": "Asia/Singapore",
}


def load_config() -> dict:
    if os.environ.get("BOT_TOKEN"):
        return {
            "bot_token": os.environ["BOT_TOKEN"],
            "timezone": os.environ.get("TIMEZONE", "Asia/Singapore"),
        }

    if not CONFIG_PATH.exists():
        CONFIG_PATH.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
        print(f"Created {CONFIG_PATH}.")
        print("Open it and paste your bot token from @BotFather, then run the bot again.")
        sys.exit(1)

    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))

    if not config.get("bot_token") or config["bot_token"] == TOKEN_PLACEHOLDER:
        print(f"No bot token set in {CONFIG_PATH}.")
        print("1. Open Telegram and message @BotFather")
        print("2. Send /newbot and follow the steps")
        print("3. Copy the token into config.json as bot_token")
        sys.exit(1)

    return config


CONFIG = None
TZ = None


def init():
    global CONFIG, TZ
    CONFIG = load_config()
    TZ = ZoneInfo(CONFIG.get("timezone", "Asia/Singapore"))
