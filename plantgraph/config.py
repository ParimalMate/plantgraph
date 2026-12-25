"""Settings: config.toml for behavior, environment variables for addresses."""

import os
import tomllib
from pathlib import Path

CONFIG_FILE = Path(__file__).with_name("config.toml")


def load_config(path: Path = CONFIG_FILE) -> dict:
    with path.open("rb") as file:
        return tomllib.load(file)


def database_url() -> str:
    try:
        return os.environ["DATABASE_URL"]
    except KeyError:
        raise SystemExit("DATABASE_URL is not set. See .env.example.") from None


def historian_url() -> str:
    return os.environ.get("HISTORIAN_URL", "http://127.0.0.1:8001")


def mqtt_host() -> str:
    return os.environ.get("MQTT_HOST", "127.0.0.1")


def mqtt_port() -> int:
    return int(os.environ.get("MQTT_PORT", "1883"))
