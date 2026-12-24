"""A thread per rambling, kept in sync with the comments on the site.

The site posts its own comments into the threads, through a webhook. This cog does the rest:
opens a thread under each announcement, and tells the site what people write in it. Anything
missed while the bot or the site was down is picked up by catch_up().
"""

import asyncio
import logging
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..bot import Regiolantern
from ..site import SiteError
from ..text import from_a_person, to_comment

log = logging.getLogger(__name__)

NOTICE = (
    "**Note that messages in this thread also appear publicly on my site**: <{url}> under your server "
    "nickname! If you edit or delete a message here it also updates on my site."
)
# the longest discord offers; a new message reopens an archived thread
ARCHIVE_AFTER_MINUTES = 10080
MAX_THREAD_NAME = 100
CATCH_UP_MINUTES = 5
# rounds between looking through whole threads rather than their latest messages: a day
FULL_EVERY = 24 * 60 // CATCH_UP_MINUTES
# discord's page size, and the most messages one sync call carries
PAGE = 100
ANNOUNCEMENTS_CHECKED = 50


class Ramblings(commands.Cog):
    def __init__(self, bot: Regiolantern) -> None:
        self.bot = bot
        self.site = bot.site
        # slug -> thread id, for threads that are open
        self.threads: dict[str, int] = {}
        # posts whose thread was deleted: they don't get another by themselves
        self.closed: set[str] = set()
        # what each thread's latest messages were when the site last took them
        self.synced: dict[int, list[dict[str, Any]]] = {}
        # one at a time, so an announcement seen twice doesn't open two threads
        self.opening = asyncio.Lock()
        self.rounds = 0

    async def cog_load(self) -> None:
        self.catch_up_loop.start()

    async def cog_unload(self) -> None:
        self.catch_up_loop.cancel()

    # --- opening threads -------------------------------------------------------

    def announced_post(self, message: discord.Message) -> str | None:
        """The slug of the post a message announces. Only the site's webhook and this bot
        announce posts; anyone else linking one is just talking."""
        if message.channel.id != self.bot.config.ramblings_channel_id:
            return None
        if message.webhook_id is None and message.author != self.bot.user:
            return None
        slugs = (self.site.slug_of(embed.url) for embed in message.embeds)
        return next((slug for slug in slugs if slug), None)

    async def open_thread(self, message: discord.Message, slug: str) -> None:
        """Gives an announcement its thread, or finishes setting up the one it has."""
        async with self.opening:
            if slug in self.threads or slug in self.closed:
                return
            if message.flags.has_thread:
                # a thread opened from a message shares its id
                try:
                    thread = await message.guild.fetch_channel(message.id)
                except discord.NotFound:
                    log.warning("The thread for %s was deleted; not opening another.", slug)
                    self.closed.add(slug)
                    return
            else:
                title = next(e.title for e in message.embeds if self.site.slug_of(e.url) == slug)
                thread = await message.create_thread(
                    name=(title or slug)[:MAX_THREAD_NAME], auto_archive_duration=ARCHIVE_AFTER_MINUTES
                )
                log.info("Opened a thread for %s", slug)
            # before the thread is registered: nothing is published without the notice up
            await self.post_notice(thread, slug)
            self.threads[slug] = thread.id
        await self.site.call("register", slug=slug, thread_id=str(thread.id))

    async def try_open_thread(self, message: discord.Message, slug: str) -> None:
        try:
            await self.open_thread(message, slug)
        except (SiteError, discord.HTTPException) as err:
            log.warning("Opening the thread for %s: %s. Trying again later.", slug, err)

    def notice_text(self, slug: str) -> str:
        return NOTICE.format(url=f"{self.site.base_url}/ramblings/{slug}")

    async def find_notice(self, thread: discord.Thread) -> discord.Message | None:
        """The bot's first message in the thread. Only reminders set there can come after it."""
        async for message in thread.history(limit=PAGE, oldest_first=True):
            if message.author == self.bot.user and message.type is discord.MessageType.default:
                return message
        return None

    async def update_notice(self, thread: discord.Thread, slug: str) -> None:
        """Rewrites a notice posted before NOTICE was last changed."""
        # discord refuses edits in an archived thread; it gets its turn once someone writes in it
        if thread.archived:
            return
        notice = await self.find_notice(thread)
        if notice and notice.content != self.notice_text(slug):
            await notice.edit(content=self.notice_text(slug))
            log.info("Updated the notice in %s", slug)

    async def post_notice(self, thread: discord.Thread, slug: str) -> None:
        if await self.find_notice(thread):
            return
        notice = await thread.send(self.notice_text(slug), suppress_embeds=True)
        try:
            await notice.pin()
        except discord.Forbidden:
            log.warning("Can't pin the notice in %s: the bot needs the Pin Messages permission.", slug)

    @app_commands.command(name="open-thread", description="Open the comment thread for an older rambling.")
    @app_commands.describe(slug="The post's address after /ramblings/")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def open_thread_command(self, interaction: discord.Interaction, slug: str) -> None:
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Only the bot's owner can do that.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await interaction.followup.send(await self.announce_older(slug), ephemeral=True)
        except (SiteError, discord.HTTPException) as err:
            log.warning("/open-thread %s: %s", slug, err)
            await interaction.followup.send(f"That didn't fully work: {err}", ephemeral=True)

    async def announce_older(self, slug: str) -> str:
        """Posts an announcement for a post that never had one, and opens its thread."""
        # the site knows about threads this run of the bot may not have seen
        await self.check_in()
        if slug in self.threads:
            return f"It already has a thread: <#{self.threads[slug]}>"
        posts = await self.site.posts()
        post = next((p for p in posts if p.slug == slug), None)
        if post is None:
            return "No such post. There are: " + ", ".join(p.slug for p in posts)
        self.closed.discard(slug)
        channel = await self.channel(self.bot.config.ramblings_channel_id)
        embed = discord.Embed(title=post.title, url=post.url, description=post.summary, color=0xFF928C)
        await self.open_thread(await channel.send(embed=embed), slug)
        return f"Opened <#{self.threads[slug]}>"

    # --- as it happens -----------------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.channel.id in self.threads.values():
            await self.forward(message)
        elif slug := self.announced_post(message):
            await self.try_open_thread(message, slug)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, event: discord.RawMessageUpdateEvent) -> None:
        # discord also calls it an edit when a link's preview loads
        if event.channel_id in self.threads.values() and event.message.edited_at:
            await self.forward(event.message)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, event: discord.RawMessageDeleteEvent) -> None:
        await self.forward_delete(event.channel_id, [event.message_id])

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, event: discord.RawBulkMessageDeleteEvent) -> None:
        await self.forward_delete(event.channel_id, sorted(event.message_ids))

    @commands.Cog.listener()
    async def on_raw_thread_delete(self, event: discord.RawThreadDeleteEvent) -> None:
        if event.thread_id in self.threads.values():
            try:
                await self.close_thread(event.thread_id)
            except SiteError as err:
                log.warning("Closing thread %s: %s. Trying again later.", event.thread_id, err)

    async def forward(self, message: discord.Message) -> None:
        if not from_a_person(message):
            return
        comment = to_comment(message, await self.nickname(message, {}))
        if comment is None:
            # edited down to nothing the site can show
            await self.forward_delete(message.channel.id, [message.id])
            return
        await self.tell_site("message", message.channel.id, message=comment)

    async def forward_delete(self, thread_id: int, message_ids: Sequence[int]) -> None:
        if thread_id in self.threads.values():
            await self.tell_site("delete", thread_id, message_ids=[str(id) for id in message_ids])

    async def tell_site(self, action: str, thread_id: int, **fields: Any) -> None:
        try:
            await self.site.call(action, thread_id=str(thread_id), **fields)
        except SiteError as err:
            log.warning("%s. Trying again at the next catch-up.", err)
            # so catch_up() doesn't take the thread for unchanged
            self.synced.pop(thread_id, None)

    # --- catching up -------------------------------------------------------------

    @tasks.loop(minutes=CATCH_UP_MINUTES)
    async def catch_up_loop(self) -> None:
        full = self.rounds % FULL_EVERY == 0
        try:
            await self.catch_up(full)
            self.rounds += 1
        except (SiteError, discord.HTTPException) as err:
            log.warning("Catching up: %s", err)
        except Exception:
            # an error that got out would end the loop for good
            log.exception("Catching up failed")

    @catch_up_loop.before_loop
    async def before_catch_up(self) -> None:
        await self.bot.wait_until_ready()

    async def catch_up(self, full: bool) -> None:
        await self.check_in()

        channel = await self.channel(self.bot.config.ramblings_channel_id)
        async for message in channel.history(limit=ANNOUNCEMENTS_CHECKED):
            if (slug := self.announced_post(message)) and slug not in self.threads:
                await self.try_open_thread(message, slug)

        for slug, thread_id in list(self.threads.items()):
            # one thread's trouble shouldn't hold up the others
            try:
                await self.sync_thread(thread_id, full)
                if full and slug in self.threads:
                    await self.update_notice(await self.channel(thread_id), slug)
            except (SiteError, discord.HTTPException) as err:
                log.warning("Syncing %s: %s", slug, err)
                self.synced.pop(thread_id, None)

    async def check_in(self) -> None:
        """Learns which threads the site knows, and tells it about any it missed."""
        known = (await self.site.call("checkin"))["threads"]
        self.closed |= {t["slug"] for t in known if t["closed"]}
        remote = {t["slug"]: int(t["thread_id"]) for t in known if not t["closed"]}
        for slug, thread_id in self.threads.items():
            if remote.get(slug) != thread_id:
                await self.site.call("register", slug=slug, thread_id=str(thread_id))
                self.closed.discard(slug)
        self.threads = remote | self.threads

    async def sync_thread(self, thread_id: int, full: bool) -> None:
        """Sends the site a thread's messages, so it can fix whatever differs."""
        # messages newer than this may arrive while we read; on_message has those
        through = discord.utils.time_snowflake(discord.utils.utcnow() - timedelta(seconds=5), high=True)
        try:
            thread = await self.channel(thread_id)
        except discord.NotFound:
            await self.close_thread(thread_id)
            return

        if full:
            messages = [m async for m in thread.history(limit=None, oldest_first=True)]
        else:
            messages = [m async for m in thread.history(limit=PAGE)][::-1]
        if not messages:
            # the notice at least should be there. discord answers with nothing when the bot may
            # not read history, and passing that on would clear the post's comments
            log.warning("Thread %s looks empty; does the bot have Read Message History?", thread_id)
            return
        after = messages[0].id - 1 if not full and len(messages) == PAGE else 0
        messages = [m for m in messages if m.id <= through]

        names: dict[int, str] = {}
        pages = [messages[i : i + PAGE] for i in range(0, len(messages), PAGE)] or [[]]
        for i, page in enumerate(pages):
            comments = []
            for message in page:
                if from_a_person(message):
                    comments.append(to_comment(message, await self.nickname(message, names)))
            comments = [c for c in comments if c]
            last = i == len(pages) - 1
            if last and not full and self.synced.get(thread_id) == comments:
                return
            end = through if last else page[-1].id
            await self.site.call(
                "sync", thread_id=str(thread_id), after=str(after), through=str(end), messages=comments
            )
            after = end
        if not full:
            self.synced[thread_id] = comments

    async def close_thread(self, thread_id: int) -> None:
        """The thread is gone from Discord, so its messages leave the site too."""
        await self.site.call("close", thread_id=str(thread_id))
        for slug in [s for s, id in self.threads.items() if id == thread_id]:
            log.info("The thread for %s was deleted.", slug)
            del self.threads[slug]
            self.closed.add(slug)
        self.synced.pop(thread_id, None)

    # --- helpers -------------------------------------------------------------------

    async def channel(self, id: int) -> Any:
        return self.bot.get_channel(id) or await self.bot.fetch_channel(id)

    async def nickname(self, message: discord.Message, names: dict[int, str]) -> str:
        """The author's server nickname. Messages read from history come without it."""
        author = message.author
        if isinstance(author, discord.Member):
            return author.display_name
        if author.id not in names:
            try:
                names[author.id] = (await message.guild.fetch_member(author.id)).display_name
            except discord.NotFound:
                # left the server
                names[author.id] = author.display_name
        return names[author.id]


async def setup(bot: Regiolantern) -> None:
    await bot.add_cog(Ramblings(bot))
