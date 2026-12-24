from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import discord
import pytest

from regiolantern.cogs.reminders import MAX_CHOICES, MAX_REMINDERS, Reminders
from regiolantern.reminders import ReminderStore

NEW_YORK = "America/New_York"
ME, SOMEONE, GUILD, CHANNEL = 7, 8, 20, 30
# 3pm on a Wednesday in New York
NOW = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)
ALL = discord.Permissions.all()


def refusal(kind: type[discord.HTTPException], status: int, code: int = 0) -> discord.HTTPException:
    return kind(SimpleNamespace(status=status, reason="no"), {"code": code, "message": "no"})


FORBIDDEN = refusal(discord.Forbidden, 403, 50001)


class World:
    """The cog with a real store, a fake Discord, and a clock to turn."""

    def __init__(self, path: Any) -> None:
        self.now = NOW
        self.channel = SimpleNamespace(send=AsyncMock())
        self.dm = SimpleNamespace(send=AsyncMock())
        self.guild = SimpleNamespace(fetch_member=AsyncMock())
        self.store = ReminderStore(path)
        self.bot = SimpleNamespace(
            reminders=self.store,
            get_guild=lambda id: self.guild,
            get_partial_messageable=lambda id: self.channel,
            create_dm=AsyncMock(return_value=self.dm),
        )
        self.cog = Reminders(self.bot)

    def interaction(self, user: int = ME, **changes: Any) -> Any:
        fields = {
            "user": SimpleNamespace(id=user),
            "guild_id": GUILD,
            "channel_id": CHANNEL,
            "channel": SimpleNamespace(id=CHANNEL),
            "permissions": discord.Permissions(view_channel=True, send_messages=True),
            "app_permissions": ALL,
            "response": SimpleNamespace(send_message=AsyncMock()),
        }
        return SimpleNamespace(**(fields | changes))

    async def run(self, command: Any, *args: Any, by: Any = None, **options: Any) -> str:
        by = by or self.interaction()
        await command.callback(self.cog, by, *args, **options)
        sent = by.response.send_message.await_args
        assert sent.kwargs["ephemeral"]
        return sent.args[0] if sent.args else sent.kwargs["embed"].description

    async def set(self, text: str = "Raid", time: str = "6pm", by: Any = None, **options: Any) -> str:
        return await self.run(self.cog.set_command, text, time, by=by, **({"timezone": NEW_YORK} | options))

    async def pass_time(self, **amount: float) -> None:
        self.now += timedelta(**amount)
        await self.cog.deliver_due()


@pytest.fixture
def world(tmp_path, monkeypatch):
    world = World(tmp_path / "reminders.db")
    monkeypatch.setattr(discord.utils, "utcnow", lambda: world.now)
    yield world
    world.store.close()


def sent(channel: Any) -> list[str]:
    return [call.args[0] for call in channel.send.await_args_list]


class TestSetting:
    async def test_needs_a_time_zone_once(self, world: World):
        assert "time zone" in await world.set(timezone=None)
        assert world.store.of_user(ME) == []
        await world.set()
        await world.set(timezone=None)
        assert [r.due.hour for r in world.store.of_user(ME)] == [23, 23]

    async def test_says_when_it_will_ping(self, world: World):
        answer = await world.set(repeat="tue, thu")
        due = int(datetime(2026, 12, 24, 23, tzinfo=UTC).timestamp())
        assert f"<t:{due}:F>" in answer and "every Tue and Thu" in answer

    async def test_a_mistake_saves_nothing(self, world: World):
        assert "as a time" in await world.set(time="6")
        assert world.store.of_user(ME) == [] and world.store.zone(ME) is None

    async def test_needs_permission_to_post_unless_private(self, world: World):
        nothing = discord.Permissions.none()
        for who in ("permissions", "app_permissions"):
            assert "can't post" in await world.set(by=world.interaction(**{who: nothing}))
            assert "DM" in await world.set(by=world.interaction(**{who: nothing}), private=True)
        assert all(r.private for r in world.store.of_user(ME))

    async def test_has_a_limit(self, world: World):
        for _ in range(MAX_REMINDERS):
            await world.set("*" * 1000, repeat="mon tue wed thu fri sat")
        assert "the most" in await world.set()
        assert len(world.store.of_user(ME)) == MAX_REMINDERS
        assert len(await world.run(world.cog.list_command)) <= 4096


class TestDelivering:
    async def test_pings_once_when_due(self, world: World):
        await world.set("Raid <@8> @everyone")
        await world.pass_time(hours=2, minutes=59)
        assert sent(world.channel) == []
        await world.pass_time(minutes=1)
        await world.pass_time(minutes=1)
        assert sent(world.channel) == ["<@7> **Reminder:** Raid <@8> @everyone"]
        assert world.store.of_user(ME) == []

    async def test_pings_nobody_but_the_owner(self, world: World):
        await world.set()
        await world.pass_time(hours=3)
        options = world.channel.send.await_args.kwargs
        allowed = options["allowed_mentions"].to_dict()
        assert allowed["parse"] == [] and allowed["users"] == [ME]
        assert options["suppress_embeds"]

    async def test_repeats(self, world: World):
        await world.set(repeat="tue, thu")
        days = []
        for _ in range(14):
            before = len(sent(world.channel))
            await world.pass_time(days=1)
            if len(sent(world.channel)) > before:
                days.append(world.now.day)
        # set on wednesday the 23rd at 3pm and checked at 3pm, so each shows up the day after
        assert days == [25, 30, 1, 6]
        assert "/remind cancel 1" in sent(world.channel)[0]

    async def test_missed_ones_are_sent_late_and_once(self, world: World):
        await world.set(repeat="daily")
        await world.pass_time(days=5)
        await world.pass_time(minutes=1)
        [ping] = sent(world.channel)
        assert "late" in ping
        assert world.store.of_user(ME)[0].due > world.now

    async def test_private_ones_go_by_dm(self, world: World):
        await world.set(private=True)
        await world.pass_time(hours=3)
        assert len(sent(world.dm)) == 1 and sent(world.channel) == []

    async def test_falls_back_to_a_dm(self, world: World):
        world.channel.send.side_effect = FORBIDDEN
        await world.set()
        await world.pass_time(hours=3)
        assert f"couldn't post this in <#{CHANNEL}>" in sent(world.dm)[0]
        assert world.store.of_user(ME) == []

    async def test_gives_up_when_nothing_is_allowed(self, world: World):
        world.channel.send.side_effect = world.dm.send.side_effect = FORBIDDEN
        await world.set()
        await world.set(repeat="daily")
        await world.pass_time(hours=3)
        [repeating] = world.store.of_user(ME)
        assert repeating.due > world.now

    async def test_tries_again_after_an_outage(self, world: World):
        world.channel.send.side_effect = refusal(discord.DiscordServerError, 503)
        await world.set()
        await world.pass_time(hours=3)
        await world.pass_time(seconds=5)
        assert world.channel.send.await_count == 1
        world.channel.send.side_effect = None
        await world.pass_time(minutes=1)
        assert world.channel.send.await_count == 2
        assert sent(world.dm) == [] and world.store.of_user(ME) == []

    async def test_one_failure_does_not_hold_up_the_rest(self, world: World):
        world.channel.send.side_effect = [OSError("offline"), None]
        await world.set("first")
        await world.set("second")
        await world.pass_time(hours=3)
        assert [r.text for r in world.store.of_user(ME)] == ["first"]

    async def test_stops_for_people_who_left(self, world: World):
        world.guild.fetch_member.side_effect = refusal(discord.NotFound, 404, 10007)
        await world.set(repeat="daily")
        await world.pass_time(hours=3)
        assert sent(world.channel) == [] and world.store.of_user(ME) == []

    async def test_cancelling_during_the_send_sticks(self, world: World):
        await world.set(repeat="daily")
        world.channel.send.side_effect = lambda *_, **__: world.store.delete(1)
        await world.pass_time(hours=3)
        assert world.store.of_user(ME) == []


class TestManaging:
    async def test_lists_only_your_own(self, world: World):
        await world.set("mine")
        await world.set("theirs", by=world.interaction(SOMEONE))
        listed = await world.run(world.cog.list_command)
        assert "mine" in listed and "theirs" not in listed

    async def test_cancels(self, world: World):
        await world.set()
        assert "Cancelled" in await world.run(world.cog.cancel_command, "#1")
        assert world.store.of_user(ME) == []

    @pytest.mark.parametrize("typed", ["2", "raid", "", "²", "9" * 30])
    async def test_cancelling_nothing(self, world: World, typed: str):
        await world.set()
        assert "no such" in await world.run(world.cog.cancel_command, typed)

    async def test_only_moderators_cancel_for_others(self, world: World):
        await world.set("public")
        await world.set("secret", private=True)
        assert "no such" in await world.run(world.cog.cancel_command, "1", by=world.interaction(SOMEONE))
        moderator = world.interaction(SOMEONE, permissions=ALL)
        assert "no such" in await world.run(world.cog.cancel_command, "2", by=moderator)
        elsewhere = world.interaction(SOMEONE, permissions=ALL, guild_id=21)
        assert "no such" in await world.run(world.cog.cancel_command, "1", by=elsewhere)
        assert "Cancelled" in await world.run(world.cog.cancel_command, "1", by=moderator)

    async def test_reminders_follow_a_new_time_zone(self, world: World):
        await world.set()
        await world.set(repeat="daily")
        await world.run(world.cog.timezone_command, "pacific")
        assert [r.due for r in world.store.of_user(ME)] == [NOW + timedelta(hours=6)] * 2
        # 6pm has passed in london: the repeating one waits for tomorrow's
        await world.run(world.cog.timezone_command, "Europe/London")
        once, daily = world.store.of_user(ME)
        assert once.due == NOW - timedelta(hours=2)
        assert daily.due == NOW + timedelta(hours=22)

    async def test_survives_a_restart(self, world: World, tmp_path):
        await world.set(repeat="tue, thu")
        again = ReminderStore(tmp_path / "reminders.db")
        assert again.of_user(ME) == world.store.of_user(ME) and again.zone(ME) == NEW_YORK
        again.close()


class TestSuggesting:
    async def test_dates(self, world: World):
        suggest = world.cog.suggest_dates
        everything = await suggest(world.interaction(), "")
        assert len(everything) == MAX_CHOICES and everything[0].value == "today"
        assert (await suggest(world.interaction(), "feb 3"))[0].value == "2027-02-03"
        assert (await suggest(world.interaction(), "tom"))[0].value == "tomorrow"

    async def test_repeats_build_up(self, world: World):
        first, *more = await world.cog.suggest_repeats(world.interaction(), "tue, thu")
        assert (first.name, first.value) == ("every Tue and Thu", "tue, thu")
        assert "tue, thu, sat" in [c.value for c in more]
        assert (await world.cog.suggest_repeats(world.interaction(), "weekd"))[0].value == "weekdays"

    async def test_zones_fit_what_discord_takes(self, world: World):
        for typed in ("", "a", "york"):
            suggested = await world.cog.suggest_zones(world.interaction(), typed)
            assert 0 < len(suggested) <= MAX_CHOICES
            assert all(len(c.name) <= 100 for c in suggested)

    async def test_your_reminders(self, world: World):
        await world.set("Raid")
        await world.set("Dentist")
        [found] = await world.cog.suggest_reminders(world.interaction(), "dent")
        assert found.value == "2"
        assert await world.cog.suggest_reminders(world.interaction(SOMEONE), "") == []
