"""Stand-ins for discord objects and the site, with just what the bot touches."""

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord

from regiolantern.site import Post, Site, SiteError

SITE = "https://site.test"
CHANNEL_ID = 10
THREAD_ID = 500
BOT = SimpleNamespace(id=1, bot=True, display_name="Regiolantern")


def member(id: int = 7, nick: str = "Nick") -> Any:
    fake = MagicMock(spec=discord.Member)
    fake.id, fake.bot, fake.display_name = id, False, nick
    return fake


def user(id: int = 7, name: str = "global name") -> Any:
    """An author as history gives it: no server nickname."""
    return SimpleNamespace(id=id, bot=False, display_name=name)


def message(id: int, content: str = "hi", **changes: Any) -> Any:
    fields: dict[str, Any] = {
        "id": id,
        "author": member(),
        "webhook_id": None,
        "type": discord.MessageType.default,
        "content": content,
        "clean_content": content,
        "attachments": [],
        "stickers": [],
        "embeds": [],
        "edited_at": None,
        "created_at": discord.utils.snowflake_time(id),
        "channel": SimpleNamespace(id=THREAD_ID),
        "guild": SimpleNamespace(fetch_member=AsyncMock(return_value=member())),
        "flags": SimpleNamespace(has_thread=False),
        "pin": AsyncMock(),
        "edit": AsyncMock(),
    }
    return SimpleNamespace(**(fields | changes))


class Channel:
    """A channel or thread that remembers its messages."""

    def __init__(self, id: int, messages: list[Any] | None = None) -> None:
        self.id = id
        self.messages = messages or []
        self.next_id = 1000
        self.archived = False

    async def history(self, limit: int | None, oldest_first: bool = False) -> AsyncIterator[Any]:
        ordered = sorted(self.messages, key=lambda m: m.id, reverse=not oldest_first)
        for m in ordered[:limit]:
            yield m

    async def send(self, content: str = "", embed: Any = None, suppress_embeds: bool = False) -> Any:
        self.next_id += 1
        sent = message(self.next_id, content, author=BOT, channel=self, embeds=[embed] if embed else [])
        sent.create_thread = AsyncMock(return_value=Channel(self.next_id))
        self.messages.append(sent)
        return sent


class FakeSite(Site):
    """Records calls instead of making them. Actions named in `down` fail."""

    def __init__(self) -> None:
        super().__init__(SITE, "token")
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.known: list[dict[str, Any]] = []
        self.down: set[str] = set()

    async def call(self, action: str, **fields: Any) -> dict[str, Any]:
        if action in self.down:
            raise SiteError(f"{action} failed")
        self.calls.append((action, fields))
        return {"threads": self.known} if action == "checkin" else {}

    async def posts(self) -> list[Post]:
        return [Post("old-post", "Old post", f"{SITE}/ramblings/old-post", "About it")]

    def sent(self, action: str) -> list[dict[str, Any]]:
        return [fields for name, fields in self.calls if name == action]


def not_found() -> discord.NotFound:
    return discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Channel")
