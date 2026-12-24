"""The bot itself. Features live in cogs/; add one to COGS to load it."""

import discord
from discord.ext import commands

from .config import Config
from .reminders import ReminderStore
from .site import Site

COGS = ("regiolantern.cogs.ramblings", "regiolantern.cogs.reminders", "regiolantern.cogs.gifs")

# for commands typed as a message; pinging the bot works too. phones like to start with a capital
PREFIXES = ("r!", "R!")


class Regiolantern(commands.Bot):
    def __init__(self, config: Config) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        # privileged: turned on in the Developer Portal, on the Bot page
        intents.message_content = True
        super().__init__(
            command_prefix=commands.when_mentioned_or(*PREFIXES),
            case_insensitive=True,
            help_command=None,
            intents=intents,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.config = config
        self.site = Site(config.site_url, config.sync_token)
        self.reminders = ReminderStore(config.data_dir / "reminders.db")

    async def setup_hook(self) -> None:
        for cog in COGS:
            await self.load_extension(cog)
        await self.tree.sync()

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        # someone talking to the bot, or to another one with the same prefix
        if not isinstance(error, commands.CommandNotFound):
            await super().on_command_error(ctx, error)

    async def close(self) -> None:
        await super().close()
        await self.site.close()
        self.reminders.close()
