from itertools import pairwise
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import discord
import pytest

from regiolantern.cogs.ramblings import MAX_THREAD_NAME, PAGE, Ramblings

from .fakes import BOT, CHANNEL_ID, SITE, THREAD_ID, Channel, FakeSite, message, not_found, user

POST = "why-i-cook"


class World:
    """The cog with a fake site and server around it."""

    def __init__(self) -> None:
        self.site = FakeSite()
        self.home = Channel(CHANNEL_ID)
        self.thread = Channel(THREAD_ID, [message(501, "notice", author=BOT)])
        self.channels: dict[int, Any] = {CHANNEL_ID: self.home, THREAD_ID: self.thread}
        self.bot = SimpleNamespace(
            site=self.site,
            user=BOT,
            config=SimpleNamespace(ramblings_channel_id=CHANNEL_ID),
            get_channel=self.channels.get,
            fetch_channel=AsyncMock(side_effect=not_found()),
            is_owner=AsyncMock(return_value=True),
        )
        self.cog = Ramblings(self.bot)

    def open(self, slug: str = POST) -> None:
        self.cog.threads[slug] = THREAD_ID
        self.site.known.append({"slug": slug, "thread_id": str(THREAD_ID), "closed": False})

    def announcement(self, slug: str = POST, **changes: Any) -> Any:
        embed = SimpleNamespace(url=f"{SITE}/ramblings/{slug}", title="Why I cook")
        fields = {"webhook_id": 99, "channel": self.home, "embeds": [embed]} | changes
        fake = message(600, "New rambling on the site!", **fields)
        fake.new_thread = Channel(600)
        fake.create_thread = AsyncMock(return_value=fake.new_thread)
        return fake


@pytest.fixture
def world() -> World:
    return World()


class TestOpening:
    async def test_an_announcement_gets_a_thread_with_a_pinned_notice(self, world: World):
        announcement = world.announcement()
        await world.cog.on_message(announcement)

        assert announcement.create_thread.await_args.kwargs["name"] == "Why I cook"
        [notice] = announcement.new_thread.messages
        assert notice.content == (
            f"**Note that messages in this thread also appear publicly on my site**: <{SITE}/ramblings/{POST}> "
            "under your server nickname! If you edit or delete a message here it also updates on my site."
        )
        notice.pin.assert_awaited_once()
        assert world.site.sent("register") == [{"slug": POST, "thread_id": "600"}]

    async def test_the_same_announcement_twice_opens_one_thread(self, world: World):
        announcement = world.announcement()
        await world.cog.on_message(announcement)
        await world.cog.on_message(announcement)
        announcement.create_thread.assert_awaited_once()

    async def test_a_person_linking_a_post_opens_nothing(self, world: World):
        linked = world.announcement(webhook_id=None)
        await world.cog.on_message(linked)
        linked.create_thread.assert_not_awaited()

    async def test_a_webhook_in_another_channel_opens_nothing(self, world: World):
        elsewhere = world.announcement(channel=SimpleNamespace(id=11))
        await world.cog.on_message(elsewhere)
        elsewhere.create_thread.assert_not_awaited()

    async def test_a_long_title_is_cut_to_what_discord_takes(self, world: World):
        embed = SimpleNamespace(url=f"{SITE}/ramblings/{POST}", title="x" * 200)
        announcement = world.announcement(embeds=[embed])
        await world.cog.on_message(announcement)
        assert len(announcement.create_thread.await_args.kwargs["name"]) == MAX_THREAD_NAME

    async def test_nothing_is_registered_when_the_notice_cannot_be_posted(self, world: World):
        announcement = world.announcement()
        response = SimpleNamespace(status=500, reason="oops")
        announcement.new_thread.send = AsyncMock(side_effect=discord.HTTPException(response, "oops"))
        await world.cog.on_message(announcement)
        assert world.cog.threads == {}
        assert world.site.calls == []

    async def test_registration_is_retried_when_the_site_was_down(self, world: World):
        world.site.down.add("register")
        await world.cog.on_message(world.announcement())
        world.site.down.clear()
        await world.cog.check_in()
        assert world.site.sent("register") == [{"slug": POST, "thread_id": "600"}]

    async def test_catching_up_opens_a_thread_missed_while_offline(self, world: World):
        announcement = world.announcement()
        world.home.messages.append(announcement)
        await world.cog.catch_up(full=False)
        announcement.create_thread.assert_awaited_once()

    async def test_catching_up_adopts_a_thread_that_already_exists(self, world: World):
        announcement = world.announcement(flags=SimpleNamespace(has_thread=True))
        announcement.guild.fetch_channel = AsyncMock(return_value=world.thread)
        world.home.messages.append(announcement)
        await world.cog.catch_up(full=False)
        announcement.create_thread.assert_not_awaited()
        assert world.cog.threads == {POST: THREAD_ID}
        # it has its notice already
        assert len(world.thread.messages) == 1

    async def test_a_closed_post_does_not_get_a_new_thread(self, world: World):
        world.site.known.append({"slug": POST, "thread_id": "600", "closed": True})
        announcement = world.announcement()
        world.home.messages.append(announcement)
        await world.cog.catch_up(full=False)
        announcement.create_thread.assert_not_awaited()

    async def test_a_thread_that_cannot_open_does_not_stop_the_others_syncing(self, world: World):
        world.open("other-post")
        announcement = world.announcement()
        response = SimpleNamespace(status=403, reason="Forbidden")
        announcement.create_thread = AsyncMock(side_effect=discord.Forbidden(response, "no"))
        world.home.messages.append(announcement)
        await world.cog.catch_up(full=False)
        assert len(world.site.sent("sync")) == 1

    async def test_an_older_post_can_be_given_a_thread(self, world: World):
        reply = await world.cog.announce_older("old-post")
        [announcement] = world.home.messages
        assert announcement.embeds[0].url == f"{SITE}/ramblings/old-post"
        assert reply == f"Opened <#{announcement.id}>"
        assert await world.cog.announce_older("old-post") == f"It already has a thread: <#{announcement.id}>"
        assert len(world.home.messages) == 1

    async def test_an_unknown_post_lists_the_real_ones(self, world: World):
        assert "old-post" in await world.cog.announce_older("nope")
        assert world.home.messages == []


class TestForwarding:
    async def test_a_message_is_sent_with_the_nickname(self, world: World):
        world.open()
        await world.cog.on_message(message(700, "nice post"))
        [sent] = world.site.sent("message")
        assert sent["thread_id"] == str(THREAD_ID)
        assert sent["message"]["id"] == "700"
        assert sent["message"]["name"] == "Nick"
        assert sent["message"]["body"] == "nice post"

    @pytest.mark.parametrize(
        "changes",
        [{"webhook_id": 99}, {"author": BOT}, {"type": discord.MessageType.pins_add}],
        ids=["the site's own comments", "bots", "system notices"],
    )
    async def test_nothing_loops_back(self, world: World, changes: dict[str, Any]):
        world.open()
        await world.cog.on_message(message(700, **changes))
        assert world.site.calls == []

    async def test_other_channels_stay_private(self, world: World):
        world.open()
        elsewhere = SimpleNamespace(id=12)
        await world.cog.on_message(message(700, channel=elsewhere))
        await world.cog.on_raw_message_delete(SimpleNamespace(channel_id=12, message_id=700))
        edited = message(700, channel=elsewhere, edited_at=discord.utils.utcnow())
        await world.cog.on_raw_message_edit(SimpleNamespace(channel_id=12, message=edited))
        assert world.site.calls == []

    async def test_an_edit_is_sent_but_a_loading_preview_is_not(self, world: World):
        world.open()
        preview = SimpleNamespace(channel_id=THREAD_ID, message=message(700))
        await world.cog.on_raw_message_edit(preview)
        assert world.site.calls == []
        edited = message(700, "fixed", edited_at=discord.utils.utcnow())
        await world.cog.on_raw_message_edit(SimpleNamespace(channel_id=THREAD_ID, message=edited))
        assert world.site.sent("message")[0]["message"]["body"] == "fixed"

    async def test_a_message_edited_down_to_nothing_is_removed(self, world: World):
        world.open()
        edited = message(700, "", edited_at=discord.utils.utcnow())
        await world.cog.on_raw_message_edit(SimpleNamespace(channel_id=THREAD_ID, message=edited))
        assert world.site.sent("delete") == [{"thread_id": str(THREAD_ID), "message_ids": ["700"]}]

    async def test_deletes_are_sent(self, world: World):
        world.open()
        await world.cog.on_raw_message_delete(SimpleNamespace(channel_id=THREAD_ID, message_id=700))
        bulk = SimpleNamespace(channel_id=THREAD_ID, message_ids={702, 701})
        await world.cog.on_raw_bulk_message_delete(bulk)
        assert [d["message_ids"] for d in world.site.sent("delete")] == [["700"], ["701", "702"]]

    async def test_a_deleted_thread_is_closed(self, world: World):
        world.open()
        await world.cog.on_raw_thread_delete(SimpleNamespace(thread_id=THREAD_ID))
        assert world.site.sent("close") == [{"thread_id": str(THREAD_ID)}]
        assert world.cog.threads == {}
        assert world.cog.closed == {POST}


class TestCatchingUp:
    async def test_sends_what_is_in_the_thread_without_the_notice(self, world: World):
        world.open()
        world.thread.messages.append(message(700, "missed", author=user()))
        await world.cog.catch_up(full=False)
        [sync] = world.site.sent("sync")
        assert [(c["id"], c["name"], c["body"]) for c in sync["messages"]] == [("700", "Nick", "missed")]
        assert sync["after"] == "0"

    async def test_someone_who_left_keeps_their_global_name(self, world: World):
        world.open()
        left = message(700, author=user())
        left.guild.fetch_member = AsyncMock(side_effect=not_found())
        world.thread.messages.append(left)
        await world.cog.catch_up(full=False)
        assert world.site.sent("sync")[0]["messages"][0]["name"] == "global name"

    async def test_an_unchanged_thread_is_sent_once(self, world: World):
        world.open()
        await world.cog.catch_up(full=False)
        await world.cog.catch_up(full=False)
        assert len(world.site.sent("sync")) == 1

    async def test_a_delete_the_site_missed_is_made_good(self, world: World):
        world.open()
        await world.cog.catch_up(full=False)
        # came and went between two rounds, and only its arrival got through
        await world.cog.on_message(message(700))
        world.site.down.add("delete")
        await world.cog.on_raw_message_delete(SimpleNamespace(channel_id=THREAD_ID, message_id=700))
        await world.cog.catch_up(full=False)
        assert [s["messages"] for s in world.site.sent("sync")] == [[], []]

    async def test_a_long_thread_leaves_older_messages_alone(self, world: World):
        world.open()
        world.thread.messages += [message(1000 + i) for i in range(PAGE + 20)]
        await world.cog.catch_up(full=False)
        [sync] = world.site.sent("sync")
        assert len(sync["messages"]) == PAGE
        assert sync["after"] == str(1000 + 20 - 1)

    async def test_a_full_round_covers_everything_without_gaps(self, world: World):
        world.open()
        world.thread.messages += [message(1000 + i) for i in range(PAGE * 2 + 5)]
        await world.cog.catch_up(full=True)
        syncs = world.site.sent("sync")
        assert sum(len(s["messages"]) for s in syncs) == PAGE * 2 + 5
        assert syncs[0]["after"] == "0"
        assert all(a["through"] == b["after"] for a, b in pairwise(syncs))

    async def test_a_full_round_rewrites_an_outdated_notice_only(self, world: World):
        world.open()
        [notice] = world.thread.messages
        await world.cog.catch_up(full=False)
        notice.edit.assert_not_awaited()
        await world.cog.catch_up(full=True)
        notice.edit.assert_awaited_once_with(content=world.cog.notice_text(POST))

        notice.content = world.cog.notice_text(POST)
        await world.cog.catch_up(full=True)
        notice.edit.assert_awaited_once()

    async def test_a_notice_in_an_archived_thread_is_left_alone(self, world: World):
        world.open()
        world.thread.archived = True
        await world.cog.catch_up(full=True)
        world.thread.messages[0].edit.assert_not_awaited()

    async def test_a_message_newer_than_the_range_is_left_to_on_message(self, world: World):
        world.open()
        now = discord.utils.time_snowflake(discord.utils.utcnow(), high=True)
        world.thread.messages.append(message(now))
        await world.cog.catch_up(full=False)
        [sync] = world.site.sent("sync")
        assert sync["messages"] == []
        assert int(sync["through"]) < now

    async def test_an_unreadable_thread_does_not_clear_the_comments(self, world: World):
        world.open()
        world.thread.messages.clear()
        await world.cog.catch_up(full=True)
        assert world.site.sent("sync") == []

    async def test_a_thread_deleted_while_offline_is_closed(self, world: World):
        world.open()
        del world.channels[THREAD_ID]
        await world.cog.catch_up(full=False)
        assert world.site.sent("close") == [{"thread_id": str(THREAD_ID)}]

    async def test_the_loop_survives_a_site_that_is_down(self, world: World):
        world.site.down.add("checkin")
        await world.cog.catch_up_loop.coro(world.cog)
        assert world.cog.rounds == 0
        world.site.down.clear()
        await world.cog.catch_up_loop.coro(world.cog)
        assert world.cog.rounds == 1
