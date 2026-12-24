"""Settings, read from the environment (or a .env file in the working directory)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


class ConfigError(Exception):
    """A setting is missing or can't be used."""


@dataclass(frozen=True)
class Config:
    discord_token: str = field(repr=False)
    ramblings_channel_id: int
    site_url: str
    sync_token: str = field(repr=False)
    data_dir: Path
    caption_font: Path


def load_config(env: Mapping[str, str] = os.environ) -> Config:
    names = ("DISCORD_TOKEN", "RAMBLINGS_CHANNEL_ID", "SITE_URL", "DISCORD_SYNC_TOKEN")
    values = {name: env.get(name, "").strip() for name in names}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ConfigError(f"Missing settings: {', '.join(missing)}. See .env.example.")

    if not values["RAMBLINGS_CHANNEL_ID"].isdecimal():
        raise ConfigError("RAMBLINGS_CHANNEL_ID must be a channel ID (digits only).")

    site_url = values["SITE_URL"].rstrip("/")
    parts = urlsplit(site_url)
    local = parts.hostname in ("localhost", "127.0.0.1")
    # the sync token goes with every request, so never in the clear
    if not parts.hostname or parts.scheme != "https" and not (local and parts.scheme == "http"):
        raise ConfigError("SITE_URL must start with https:// (http:// only for localhost).")

    data_dir = Path(env.get("DATA_DIR", "").strip() or "data")
    return Config(
        discord_token=values["DISCORD_TOKEN"],
        ramblings_channel_id=int(values["RAMBLINGS_CHANNEL_ID"]),
        site_url=site_url,
        sync_token=values["DISCORD_SYNC_TOKEN"],
        data_dir=data_dir,
        caption_font=Path(env.get("CAPTION_FONT", "").strip() or data_dir / "futura.otf"),
    )
