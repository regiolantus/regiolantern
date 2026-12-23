"""Turns Discord messages into the site's comments, which are plain text."""

import re
from datetime import UTC, datetime
from typing import Any

import discord

# the site's limit (MAX_BODY in its src/types/comments.ts)
MAX_BODY = 2000

CUSTOM_EMOJI = re.compile(r"<a?(:\w+:)\d+>")
TIMESTAMP = re.compile(r"<t:(-?\d+)(?::\w)?>")
WRITTEN_BY_PEOPLE = (discord.MessageType.default, discord.MessageType.reply)


def from_a_person(message: discord.Message) -> bool:
    """False for bots, webhooks (the site's own comments arrive as one) and system notices."""
    return not message.author.bot and message.webhook_id is None and message.type in WRITTEN_BY_PEOPLE


def body_of(message: discord.Message) -> str:
    """The message as plain text; empty when nothing in it can be shown."""
    # clean_content names mentions, and puts an invisible space in @everyone
    text = message.clean_content.replace("@\u200b", "@")
    text = CUSTOM_EMOJI.sub(r"\1", text)
    text = TIMESTAMP.sub(_date, text)
    extras = [_label(attachment) for attachment in message.attachments]
    extras += ["[sticker]"] * len(message.stickers)
    text = "\n".join(part for part in (text.strip(), " ".join(extras)) if part)
    return text if len(text) <= MAX_BODY else text[: MAX_BODY - 1] + "…"


def to_comment(message: discord.Message, name: str) -> dict[str, Any] | None:
    """What the site stores for a message, or None when it isn't a comment."""
    if not from_a_person(message):
        return None
    body = body_of(message)
    if not body:
        return None
    return {
        "id": str(message.id),
        "author_id": str(message.author.id),
        "name": name,
        "body": body,
        "created_at": message.created_at.isoformat(),
        "edited_at": message.edited_at.isoformat() if message.edited_at else None,
    }


def _label(attachment: discord.Attachment) -> str:
    kind = (attachment.content_type or "").split("/")[0]
    return f"[{kind}]" if kind in ("image", "video", "audio") else "[file]"


def _date(match: re.Match[str]) -> str:
    try:
        return datetime.fromtimestamp(int(match[1]), UTC).strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, OverflowError, OSError):
        return match[0]
