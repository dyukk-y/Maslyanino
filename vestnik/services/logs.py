"""Журнал без токенов и телефонов."""

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

PHONE = re.compile(r"(?<!\d)(?:\+7|8)[\s\-(]*\d{3}[\s\-)]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)")
BOT_TOKEN = re.compile(r"\d{6,12}:[A-Za-z0-9_-]{30,}")
QUERY_TOKEN = re.compile(r"((?:access_token|token|api_key|key)=)[^&\s\"']+", re.I)


def scrub(text: str, secrets: list[str] = ()) -> str:
    for secret in secrets:
        text = text.replace(secret, "***")
    text = BOT_TOKEN.sub("***", text)
    text = QUERY_TOKEN.sub(r"\1***", text)
    return PHONE.sub("[телефон]", text)


class ScrubFormatter(logging.Formatter):
    def __init__(self, secrets: list[str]):
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self.secrets = secrets

    def format(self, record):
        return scrub(super().format(record), self.secrets)


def setup_logging(level: str, secrets: list[str], data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    fmt = ScrubFormatter(secrets)
    handlers = [
        logging.StreamHandler(),
        RotatingFileHandler(data_dir / "vestnik.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"),
    ]
    for h in handlers:
        h.setFormatter(fmt)
    logging.basicConfig(level=level.upper(), handlers=handlers, force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
