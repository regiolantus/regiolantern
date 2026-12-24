"""Reminders: /remind set, list, cancel and timezone.

A reminder pings whoever set it, and only them, in the channel it was set in or by DM. Any that
came due while the bot was down are sent when it's back.
"""

import logging
from datetime import date, datetime, timedelta
from textwrap import shorten
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..bot import Regiolantern
from ..reminders import Reminder
from ..schedule import (
    DAYS,
    BadInput,
    describe_repeat,
    find_zones,
    local_date,
    moment,
    next_time,
    parse_repeat,
    parse_zone,
    plan,
    possible_dates,
)

log = logging.getLogger(__name__)

CHECK_SECONDS = 5
RETRY_AFTER = timedelta(minutes=1)
# past this, the ping says it's late
LATE_AFTER = timedelta(minutes=2)
# /remind list has to fit in one embed
MAX_REMINDERS = 20
MAX_TEXT = 1000
# the most suggestions discord shows
MAX_CHOICES = 25
# unknown member, unknown user
GONE = (10007, 10013)

ZONE_NEEDED = (
    "I don't know your time zone yet. Fill in `timezone` on this command too, or use `/remind timezone`. "
    "I'll remember it."
)


def stamp(when: datetime) -> str:
    """Discord shows this on each reader's own clock."""
    return f"{discord.utils.format_dt(when, 'F')} ({discord.utils.format_dt(when, 'R')})"


def can_post(permissions: discord.Permissions, channel: object) -> bool:
    in_thread = isinstance(channel, discord.Thread)
    send = permissions.send_messages_in_threads if in_thread else permissions.send_messages
    return permissions.view_channel and send


def day_label(day: date) -> str:
    return f"{day:%a, %b} {day.day}, {day.year}"


def choices(labels: dict[str, str]) -> list[app_commands.Choice[str]]:
    """Suggestions from what each stands for to what it's called."""
    return [app_commands.Choice(name=name, value=value) for value, name in labels.items()][:MAX_CHOICES]


class Reminders(commands.Cog):
    remind = app_commands.Group(name="remind", description="Reminders for you.", guild_only=True)

    def __init__(self, bot: Regiolantern) -> None:
        self.bot = bot
        self.store = bot.reminders
        # reminder id -> when to try again, after discord had trouble
        self.retry: dict[int, datetime] = {}

    async def cog_load(self) -> None:
        self.deliver_loop.start()

    async def cog_unload(self) -> None:
        self.deliver_loop.cancel()

    # --- commands ------------------------------------------------------------------

    @remind.command(name="set", description="Set a reminder.")
    @app_commands.describe(
        text="What to remind you about",
        time="On your clock: 6:30pm or 18:30",
        date="tomorrow, friday, dec 30... Leave out for the next time it's that time",
        repeat="Days to repeat on: tue, thu. Or daily, weekdays, weekly",
        private="Send it to you by DM instead of pinging you in this channel",
        timezone="Only needed the first time",
    )
    async def set_command(
        self,
        interaction: discord.Interaction,
        text: app_commands.Range[str, 1, MAX_TEXT],
        time: str,
        date: str | None = None,
        repeat: str | None = None,
        private: bool = False,
        timezone: str | None = None,
    ) -> None:
        try:
            answer = self.set_reminder(interaction, text, time, date, repeat, private, timezone)
        except BadInput as err:
            answer = str(err)
        await interaction.response.send_message(answer, ephemeral=True, suppress_embeds=True)

    def set_reminder(
        self,
        interaction: discord.Interaction,
        text: str,
        time: str,
        date: str | None,
        repeat: str | None,
        private: bool,
        timezone: str | None,
    ) -> str:
        user_id = interaction.user.id
        now = discord.utils.utcnow()
        zone = parse_zone(timezone) if timezone else self.store.zone(user_id)
        if zone is None:
            raise BadInput(ZONE_NEEDED)
        if not private:
            if not can_post(interaction.app_permissions, interaction.channel):
                raise BadInput("I can't post in this channel. Set it somewhere else, or turn on `private`.")
            # or the bot would let people post where they aren't allowed to
            if not can_post(interaction.permissions, interaction.channel):
                raise BadInput("You can't post in this channel. Set it somewhere else, or turn on `private`.")
        if len(self.store.of_user(user_id)) >= MAX_REMINDERS:
            raise BadInput(
                f"You have {MAX_REMINDERS} reminders, the most I keep. `/remind cancel` one first."
            )

        local, days = plan(time, date, repeat, zone, now)
        # only now that everything typed is known to be good
        if zone != self.store.zone(user_id):
            self.change_zone(user_id, zone, now)
        reminder = self.store.add(
            user_id=user_id,
            guild_id=interaction.guild_id,
            channel_id=interaction.channel_id,
            private=private,
            text=text,
            local=local,
            days=days,
            due=moment(local, zone),
        )
        repeats = f", then {describe_repeat(days)}" if days else ""
        where = "by DM, so keep DMs from this server open" if private else "in this channel"
        return (
            f"Reminder #{reminder.id} set for {stamp(reminder.due)}{repeats}. I'll ping you {where}.\n"
            f"> {text}\n"
            f"-# Your time zone is {zone}. If that's wrong, fix it with `/remind timezone`."
        )

    @remind.command(name="list", description="See your reminders.")
    async def list_command(self, interaction: discord.Interaction) -> None:
        lines = []
        for r in self.store.of_user(interaction.user.id):
            text = discord.utils.escape_markdown(shorten(r.text, 40, placeholder="…"))
            repeats = f", {describe_repeat(r.days)}" if r.days else ""
            where = "DM" if r.private else f"<#{r.channel_id}>"
            lines.append(f"**#{r.id}** {text}\n{discord.utils.format_dt(r.due, 'f')}{repeats}, {where}")
        if not lines:
            await interaction.response.send_message("You have no reminders.", ephemeral=True)
            return
        embed = discord.Embed(title="Your reminders", description="\n".join(lines), color=0xFF928C)
        embed.set_footer(text=f"Time zone: {self.store.zone(interaction.user.id)}")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @remind.command(name="cancel", description="Cancel a reminder.")
    @app_commands.describe(reminder="Which one: pick it from the list, or type its number")
    async def cancel_command(self, interaction: discord.Interaction, reminder: str) -> None:
        number = reminder.strip().removeprefix("#")
        # sqlite has no room for more digits
        valid = number.isascii() and number.isdigit() and len(number) < 19
        found = self.store.get(int(number)) if valid else None
        if found is None or not self.may_cancel(interaction, found):
            answer = "You have no such reminder. `/remind list` shows the ones you have."
        else:
            self.store.delete(found.id)
            answer = f"Cancelled reminder #{found.id}: {shorten(found.text, 100, placeholder='…')}"
        await interaction.response.send_message(answer, ephemeral=True, suppress_embeds=True)

    def may_cancel(self, interaction: discord.Interaction, reminder: Reminder) -> bool:
        """Your own, or as a moderator any that posts in the server's channels."""
        if reminder.user_id == interaction.user.id:
            return True
        here = reminder.guild_id == interaction.guild_id and not reminder.private
        return here and interaction.permissions.manage_messages

    @remind.command(name="timezone", description="Set the time zone your reminders go by.")
    @app_commands.describe(timezone="Type a city near you, or a name like Eastern")
    async def timezone_command(self, interaction: discord.Interaction, timezone: str) -> None:
        now = discord.utils.utcnow()
        try:
            zone = parse_zone(timezone)
        except BadInput as err:
            answer = str(err)
        else:
            self.change_zone(interaction.user.id, zone, now)
            answer = f"Your time zone is {zone}, where it's {now.astimezone(ZoneInfo(zone)):%H:%M} now."
            if self.store.of_user(interaction.user.id):
                answer += " Your reminders keep their time of day, on this clock."
        await interaction.response.send_message(answer, ephemeral=True)

    def change_zone(self, user_id: int, zone: str, now: datetime) -> None:
        moved = []
        for r in self.store.of_user(user_id):
            local = r.local
            if r.days and moment(local, zone) <= now:
                local = next_time(local.time(), r.days, zone, now)
            moved.append((r.id, local, moment(local, zone)))
        self.store.set_zone(user_id, zone, moved)

    # --- suggestions while typing ------------------------------------------------------

    @set_command.autocomplete("timezone")
    @timezone_command.autocomplete("timezone")
    async def suggest_zones(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        now = discord.utils.utcnow()
        zones = find_zones(current)[:MAX_CHOICES]
        return choices({zone: f"{zone} (now {now.astimezone(ZoneInfo(zone)):%H:%M})" for zone in zones})

    @set_command.autocomplete("date")
    async def suggest_dates(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        today = local_date(discord.utils.utcnow(), self.store.zone(interaction.user.id) or "UTC")
        typed = current.strip().lower()
        labels = {}
        if typed:
            try:
                labels = {day.isoformat(): day_label(day) for day in list(possible_dates(typed, today))[:1]}
            except BadInput:
                pass
        # without a known zone, "today" could be a day off: these two are worked out when it's sent
        upcoming = {"today": "Today", "tomorrow": "Tomorrow"}
        for ahead in range(2, MAX_CHOICES):
            day = today + timedelta(days=ahead)
            upcoming[day.isoformat()] = day_label(day)
        return choices(labels | {value: name for value, name in upcoming.items() if typed in name.lower()})

    @set_command.autocomplete("repeat")
    async def suggest_repeats(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        typed = current.strip().lower()
        presets = {"daily": "Every day", "weekdays": "Weekdays", "weekends": "Weekends", "weekly": "Weekly"}
        presets |= {day.lower(): f"Every {day}" for day in DAYS}
        if not typed:
            return choices(presets)
        matches = {v: name for v, name in presets.items() if typed in v or typed in name.lower()}
        if "week" in typed:
            return choices(matches)
        try:
            days = parse_repeat(typed, date.min)
        except BadInput:
            return choices(matches)
        # choosing one of these fills the box, so more days can be added by choosing again
        options = [days, *(days | {day} for day in range(7) if day not in days)]
        return choices(
            {", ".join(DAYS[d][:3].lower() for d in sorted(o)): describe_repeat(o) for o in options}
        )

    @cancel_command.autocomplete("reminder")
    async def suggest_reminders(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        labels = {}
        for r in self.store.of_user(interaction.user.id):
            repeats = f" ({describe_repeat(r.days)})" if r.days else ""
            labels[str(r.id)] = f"#{r.id} {shorten(r.text, 40, placeholder='…')}{repeats}"
        return choices({id: name for id, name in labels.items() if current.lower() in name.lower()})

    # --- delivering -----------------------------------------------------------------

    @tasks.loop(seconds=CHECK_SECONDS)
    async def deliver_loop(self) -> None:
        try:
            await self.deliver_due()
        except Exception:
            # an error that got out would end the loop for good
            log.exception("Checking for due reminders failed")

    @deliver_loop.before_loop
    async def before_deliver(self) -> None:
        await self.bot.wait_until_ready()

    async def deliver_due(self) -> None:
        now = discord.utils.utcnow()
        due = self.store.due(now)
        self.retry = {r.id: self.retry[r.id] for r in due if r.id in self.retry}
        for reminder in due:
            if self.retry.get(reminder.id, now) > now:
                continue
            # one reminder's trouble shouldn't hold up the others
            try:
                await self.deliver(reminder)
            except Exception:
                log.exception("Sending reminder %s failed. Trying again in a minute.", reminder.id)
                self.retry[reminder.id] = now + RETRY_AFTER

    async def deliver(self, reminder: Reminder) -> None:
        # it may have been cancelled or moved while the ones before it were being sent
        if self.store.get(reminder.id) != reminder:
            return
        if await self.owner_left(reminder):
            log.info("Dropping reminder %s: its owner left the server.", reminder.id)
            self.store.delete(reminder.id)
            return

        content = self.ping(reminder)
        sent = False
        if not reminder.private:
            sent = await self.send(self.bot.get_partial_messageable(reminder.channel_id), reminder, content)
            content += f"\n-# I couldn't post this in <#{reminder.channel_id}>."
        if not sent and not await self.send(None, reminder, content):
            log.warning("Reminder %s couldn't be delivered.", reminder.id)

        # after sending: a crash in between repeats a ping, which beats losing one
        current = self.store.get(reminder.id)
        if current is None or current.due != reminder.due:
            return
        if reminder.days:
            self.store.move(reminder.id, *self.following(reminder))
        else:
            self.store.delete(reminder.id)

    def following(self, reminder: Reminder) -> tuple[datetime, datetime]:
        """When a repeating reminder is due after now. Ones missed in between are skipped."""
        zone = self.store.zone(reminder.user_id)
        local = next_time(reminder.local.time(), reminder.days, zone, discord.utils.utcnow())
        return local, moment(local, zone)

    def ping(self, reminder: Reminder) -> str:
        content = f"<@{reminder.user_id}> **Reminder:** {reminder.text}"
        if discord.utils.utcnow() - reminder.due > LATE_AFTER:
            content += f"\n-# Sorry, this is late. It was for {stamp(reminder.due)}."
        if reminder.days:
            _, due = self.following(reminder)
            content += (
                f"\n-# Repeats {describe_repeat(reminder.days)}, next {discord.utils.format_dt(due, 'f')}. "
                f"To stop it: `/remind cancel {reminder.id}`"
            )
        return content

    async def send(self, channel: discord.abc.Messageable | None, reminder: Reminder, content: str) -> bool:
        """Sends to a channel, or by DM if there's none. False if Discord won't allow it."""
        owner = discord.Object(reminder.user_id)
        try:
            channel = channel or await self.bot.create_dm(owner)
            await channel.send(
                content,
                # whatever the text mentions, only the owner is pinged
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[owner]),
                # no embeds: one linking a rambling would pass for its announcement
                suppress_embeds=True,
            )
        except discord.HTTPException as err:
            if err.status == 429 or err.status >= 500:
                raise
            return False
        return True

    async def owner_left(self, reminder: Reminder) -> bool:
        guild = self.bot.get_guild(reminder.guild_id)
        if guild is None:
            return False
        try:
            await guild.fetch_member(reminder.user_id)
        except discord.NotFound as err:
            return err.code in GONE
        return False


async def setup(bot: Regiolantern) -> None:
    await bot.add_cog(Reminders(bot))
