"""GIFs: makes images, GIFs and videos posted on Discord into GIFs, with a caption if wanted.

Three ways to ask: /gif with a file, Apps > Make GIF on anyone's message, or a reply to one saying
"r!gif <caption>". Discord doesn't tell bots which message a slash command replies to,
so /gif itself can't be used on someone else's.
"""

import asyncio
import io
import logging
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any
from urllib.parse import urlsplit

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from ..bot import Regiolantern
from ..gifs import MAX_CAPTION, GifError, check_ffmpeg, fallback_path, make_gif, parse_seconds
from ..text import CUSTOM_EMOJI
from .reminders import can_post

log = logging.getLogger(__name__)

MAX_SOURCE_BYTES = 50 * 1024 * 1024
# boosted servers allow more, but nobody wants to wait for it to load
MAX_GIF_BYTES = 25 * 1024 * 1024
# seconds for one GIF. with MAX_WAITING, all are done before discord stops taking answers (15 minutes)
TIMEOUT = 240
MAX_WAITING = 3
# Discord's own hosts, and where the GIFs in its picker are kept. An embed can name any address, and
# the bot shouldn't be sent to just any
HOSTS = re.compile(
    r"(cdn|media)\.discordapp\.(com|net)|images-ext-\d+\.discordapp\.net|media\d*\.tenor\.com?|static\.klipy\.com"
)

NOTHING_THERE = "There's no image, GIF or video in that message."
WENT_WRONG = "Something went wrong with that one."


@dataclass(frozen=True)
class Source:
    url: str
    name: str = "gif"
    spoiler: bool = False


def from_attachment(attachment: discord.Attachment) -> Source | None:
    if not (attachment.content_type or "").startswith(("image/", "video/")):
        return None
    name = PurePath(attachment.filename.removeprefix("SPOILER_")).stem
    return Source(attachment.url, name or "gif", attachment.is_spoiler())


def from_embed(embed: discord.Embed) -> Source | None:
    """GIFs from Discord's picker, and links straight to an image, arrive as embeds."""
    media = {"gifv": embed.video, "image": embed.thumbnail}.get(embed.type)
    url = media and (media.proxy_url or media.url)
    if not url:
        return None
    if embed.type == "image" and (media.flags.animated or "webp" in url.lower()):
        # or discord's proxy answers with only the first frame of an animated WebP
        url += ("&" if "?" in url else "?") + "animated=true"
    return Source(url)


def find_source(message: discord.Message) -> Source | None:
    """The first thing in a message that can be made into a GIF."""
    # a forwarded message keeps its contents in a snapshot
    for part in (message, *message.message_snapshots):
        found = [from_attachment(a) for a in part.attachments] + [from_embed(e) for e in part.embeds]
        if source := next(filter(None, found), None):
            return source
    return None


async def download(source: Source, target: Path) -> None:
    address = urlsplit(source.url)
    if address.scheme != "https" or not HOSTS.fullmatch(address.hostname or ""):
        raise GifError("I only take files that are on Discord.")
    try:
        async with (
            aiohttp.ClientSession() as session,
            session.get(source.url, allow_redirects=False) as res,
        ):
            if res.status != 200:
                raise GifError("I couldn't download that from Discord.")
            size = 0
            with target.open("wb") as file:
                async for chunk in res.content.iter_chunked(64 * 1024):
                    size += len(chunk)
                    if size > MAX_SOURCE_BYTES:
                        raise GifError(f"That file is too big. I take up to {MAX_SOURCE_BYTES >> 20} MB.")
                    file.write(chunk)
    except (aiohttp.ClientError, ValueError) as err:
        raise GifError("I couldn't download that from Discord.") from err


class GifForm(discord.ui.Modal, title="Make GIF"):
    caption = discord.ui.Label(
        text="Caption",
        component=discord.ui.TextInput(
            style=discord.TextStyle.paragraph, required=False, max_length=MAX_CAPTION
        ),
    )
    start = discord.ui.Label(
        text="Start",
        description="For videos: where to start, like 5 or 1:30",
        component=discord.ui.TextInput(required=False, max_length=12),
    )
    duration = discord.ui.Label(
        text="Duration",
        description="For videos: how many seconds",
        component=discord.ui.TextInput(required=False, max_length=12),
    )

    def __init__(self, cog: "Gifs", source: Source) -> None:
        super().__init__()
        self.cog = cog
        self.source = source

    async def on_submit(self, interaction: discord.Interaction) -> None:
        caption, start, duration = (
            label.component.value for label in (self.caption, self.start, self.duration)
        )
        await self.cog.answer(interaction, self.source, caption, start, duration)


class Gifs(commands.Cog):
    def __init__(self, bot: Regiolantern) -> None:
        self.bot = bot
        self.font = bot.config.caption_font
        # who has a GIF on the way
        self.waiting: set[int] = set()
        # one at a time: the server is small
        self.converting = asyncio.Lock()
        self.menu = app_commands.ContextMenu(name="Make GIF", callback=self.make_gif_menu)
        self.menu.guild_only = True

    async def cog_load(self) -> None:
        self.bot.tree.add_command(self.menu)
        if problem := await check_ffmpeg():
            log.warning("Making GIFs won't work: ffmpeg doesn't run here (%s).", problem)
        if not self.font.is_file():
            log.warning("There's no caption font at %s, so captions won't work.", self.font.absolute())
        if not fallback_path():
            log.warning("There's no fallback font, so captions in Chinese and the like show as boxes.")

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self.menu.name, type=self.menu.type)

    # --- ways to ask ---------------------------------------------------------------

    @app_commands.command(
        name="gif", description="Make an image or video into a GIF, with a caption if you like."
    )
    @app_commands.describe(
        file="An image, GIF or video",
        caption="Text to put above it",
        start="For videos: where to start, like 5 or 1:30",
        duration="For videos: how many seconds",
    )
    @app_commands.guild_only()
    async def gif_command(
        self,
        interaction: discord.Interaction,
        file: discord.Attachment,
        caption: app_commands.Range[str, 1, MAX_CAPTION] = "",
        start: str = "",
        duration: str = "",
    ) -> None:
        source = from_attachment(file)
        if source is None:
            await interaction.response.send_message("That's not an image, GIF or video.", ephemeral=True)
            return
        await self.answer(interaction, source, caption, start, duration)

    async def make_gif_menu(self, interaction: discord.Interaction, message: discord.Message) -> None:
        source = find_source(message)
        if source is None:
            await interaction.response.send_message(NOTHING_THERE, ephemeral=True)
            return
        await interaction.response.send_modal(GifForm(self, source))

    @commands.command(name="gif")
    @commands.guild_only()
    async def gif_reply(self, ctx: commands.Context, *, caption: commands.clean_content = "") -> None:
        """Replying to a message with "r!gif <caption>", or a ping instead of the prefix."""
        if not can_post(ctx.bot_permissions, ctx.channel):
            return
        try:
            if not ctx.bot_permissions.attach_files:
                raise GifError("I need the Attach Files permission here for that.")
            if not ctx.permissions.attach_files:
                raise GifError("You can't post files in this channel.")
            if len(caption) > MAX_CAPTION:
                raise GifError(f"That caption is too long. I take up to {MAX_CAPTION} characters.")
            source = find_source(await self.replied_to(ctx.message))
            if source is None:
                raise GifError(NOTHING_THERE)
            async with ctx.typing():
                file = await self.make(ctx.author.id, ctx.guild, source, caption)
            await self.respond(ctx, file=file)
        except GifError as err:
            await self.respond(ctx, str(err))
        except Exception:
            log.exception("Making a GIF failed")
            await self.respond(ctx, WENT_WRONG)

    async def respond(self, ctx: commands.Context, content: str | None = None, **options: Any) -> None:
        # discord refuses replies from who can't read the channel's history
        if ctx.bot_permissions.read_message_history:
            await ctx.reply(content, mention_author=False, **options)
        else:
            await ctx.send(content, **options)

    async def replied_to(self, message: discord.Message) -> discord.Message:
        """The message this one replies to, or itself when it's no reply."""
        reference = message.reference
        if reference is None or reference.message_id is None:
            return message
        if isinstance(reference.resolved, discord.Message):
            return reference.resolved
        try:
            return await message.channel.fetch_message(reference.message_id)
        except discord.HTTPException as err:
            raise GifError("I can't see the message you replied to.") from err

    # --- making it -----------------------------------------------------------------

    async def answer(
        self, interaction: discord.Interaction, source: Source, caption: str, start: str, duration: str
    ) -> None:
        try:
            # or the bot would let people post where they aren't allowed to
            allowed = interaction.permissions
            if not can_post(allowed, interaction.channel) or not allowed.attach_files:
                raise GifError("You can't post files in this channel.")
            seconds = parse_seconds(start) if start.strip() else 0
            length = parse_seconds(duration) if duration.strip() else None
            self.check_line(interaction.user.id)
        except GifError as err:
            await interaction.response.send_message(str(err), ephemeral=True)
            return

        await interaction.response.defer()
        try:
            file = await self.make(interaction.user.id, interaction.guild, source, caption, seconds, length)
            await interaction.followup.send(file=file)
            return
        except GifError as err:
            problem = str(err)
        except Exception:
            log.exception("Making a GIF failed")
            problem = WENT_WRONG
        # "thinking..." is there for everyone to see; what went wrong is only for who asked
        await interaction.delete_original_response()
        await interaction.followup.send(problem, ephemeral=True)

    def check_line(self, user_id: int) -> None:
        if user_id in self.waiting:
            raise GifError("I'm still working on your last one.")
        if len(self.waiting) >= MAX_WAITING:
            raise GifError("I'm busy with other GIFs. Try again in a minute.")

    async def make(
        self,
        user_id: int,
        guild: discord.Guild | None,
        source: Source,
        caption: str = "",
        start: float = 0,
        length: float | None = None,
    ) -> discord.File:
        self.check_line(user_id)
        max_bytes = min(MAX_GIF_BYTES, guild.filesize_limit if guild else MAX_GIF_BYTES)
        caption = CUSTOM_EMOJI.sub(r"\1", caption).strip()
        self.waiting.add(user_id)
        try:
            async with self.converting, asyncio.timeout(TIMEOUT):
                with tempfile.TemporaryDirectory(prefix="gif-", ignore_cleanup_errors=True) as temp:
                    folder = Path(temp)
                    # no extension, so ffmpeg goes by what's in it
                    original = folder / "original"
                    await download(source, original)
                    gif = await make_gif(original, folder, max_bytes, caption, self.font, start, length)
                    data = io.BytesIO(gif.read_bytes())
        except TimeoutError as err:
            raise GifError("That took too long. Try a shorter part of it.") from err
        finally:
            self.waiting.discard(user_id)
        return discord.File(data, f"{source.name}.gif", spoiler=source.spoiler)


async def setup(bot: Regiolantern) -> None:
    await bot.add_cog(Gifs(bot))
