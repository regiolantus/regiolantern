import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import discord
import pytest
from discord.ext import commands

from regiolantern.bot import Regiolantern
from regiolantern.config import load_config

from .test_config import ENV

BOT_ID = 1


@pytest.fixture
async def bot(tmp_path):
    bot = Regiolantern(load_config(ENV | {"DATA_DIR": str(tmp_path)}))
    await bot._async_setup_hook()
    bot._connection.user = SimpleNamespace(id=BOT_ID)
    await bot.load_extension("regiolantern.cogs.gifs")
    yield bot
    await bot.close()


def typed(content: str) -> MagicMock:
    message = MagicMock(spec=discord.Message, content=content, attachments=[])
    message.author.bot = False
    return message


@pytest.mark.parametrize("start", ["r!gif", "R!gif", "R!Gif", f"<@{BOT_ID}> gif"])
async def test_commands_take_the_prefix_or_a_ping(bot, start):
    ctx = await bot.get_context(typed(f"{start} when it works"))
    assert ctx.command.name == "gif"
    assert ctx.view.read_rest().strip() == "when it works"


@pytest.mark.parametrize("content", ["gif hi", "!gif hi", "/gif hi", "for r!gif hi"])
async def test_other_messages_are_no_commands(bot, content):
    assert (await bot.get_context(typed(content))).command is None


async def test_unknown_commands_are_ignored(bot, caplog):
    with caplog.at_level(logging.ERROR):
        await bot.process_commands(typed("r!play a song"))
        # the error handler runs in a task of its own
        await asyncio.sleep(0.01)
    assert not caplog.records


async def test_other_errors_are_logged(bot, caplog):
    with caplog.at_level(logging.ERROR):
        await bot.on_command_error(MagicMock(command=None, cog=None), commands.CommandError("broken"))
    assert len(caplog.records) == 1
