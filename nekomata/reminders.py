"""Where reminders and members' time zones are kept: a small SQLite file."""

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .config import ConfigError

# the server's SQLite is 3.26: no STRICT tables or RETURNING.
# AUTOINCREMENT so an old ping never names an id that has become someone else's
SCHEMA = """
CREATE TABLE IF NOT EXISTS zones (
    user_id INTEGER PRIMARY KEY,
    zone TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    private INTEGER NOT NULL,
    text TEXT NOT NULL,
    local TEXT NOT NULL,  -- when it's next due on its owner's clock
    days TEXT NOT NULL,   -- weekdays it repeats on, 0 is Monday; empty if once
    due INTEGER NOT NULL  -- the same moment as local, in unix time
);
CREATE INDEX IF NOT EXISTS reminders_due ON reminders (due);
CREATE INDEX IF NOT EXISTS reminders_user ON reminders (user_id);
"""


@dataclass(frozen=True)
class Reminder:
    id: int
    user_id: int
    guild_id: int
    channel_id: int
    private: bool
    text: str
    local: datetime
    days: frozenset[int]
    due: datetime


def from_row(row: sqlite3.Row) -> Reminder:
    return Reminder(
        **dict(row)
        | {
            "private": bool(row["private"]),
            "local": datetime.fromisoformat(row["local"]),
            "days": frozenset(int(day) for day in row["days"]),
            "due": datetime.fromtimestamp(row["due"], UTC),
        }
    )


class ReminderStore:
    def __init__(self, path: Path) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(path)
            self.db.row_factory = sqlite3.Row
            self.db.executescript(SCHEMA)
        except (OSError, sqlite3.Error) as err:
            raise ConfigError(f"Can't keep reminders in {path}: {err}. Check DATA_DIR.") from err

    def close(self) -> None:
        self.db.close()

    def zone(self, user_id: int) -> str | None:
        row = self.db.execute("SELECT zone FROM zones WHERE user_id = ?", (user_id,)).fetchone()
        return row["zone"] if row else None

    def set_zone(self, user_id: int, zone: str, moved: Iterable[tuple[int, datetime, datetime]]) -> None:
        """Changes someone's zone together with their reminders: (id, local, due) for each."""
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO zones (user_id, zone) VALUES (?, ?)", (user_id, zone))
            for id, local, due in moved:
                self._move(id, local, due)

    def add(
        self,
        *,
        user_id: int,
        guild_id: int,
        channel_id: int,
        private: bool,
        text: str,
        local: datetime,
        days: frozenset[int],
        due: datetime,
    ) -> Reminder:
        stored_days = "".join(str(day) for day in sorted(days))
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO reminders (user_id, guild_id, channel_id, private, text, local, days, due)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    user_id, guild_id, channel_id, private, text,
                    local.isoformat(), stored_days, int(due.timestamp()),
                ),
            )  # fmt: skip
        return self.get(cursor.lastrowid)

    def get(self, id: int) -> Reminder | None:
        row = self.db.execute("SELECT * FROM reminders WHERE id = ?", (id,)).fetchone()
        return from_row(row) if row else None

    def of_user(self, user_id: int) -> list[Reminder]:
        rows = self.db.execute("SELECT * FROM reminders WHERE user_id = ? ORDER BY due, id", (user_id,))
        return [from_row(row) for row in rows]

    def due(self, now: datetime) -> list[Reminder]:
        rows = self.db.execute(
            "SELECT * FROM reminders WHERE due <= ? ORDER BY due, id", (int(now.timestamp()),)
        )
        return [from_row(row) for row in rows]

    def move(self, id: int, local: datetime, due: datetime) -> None:
        with self.db:
            self._move(id, local, due)

    def _move(self, id: int, local: datetime, due: datetime) -> None:
        self.db.execute(
            "UPDATE reminders SET local = ?, due = ? WHERE id = ?",
            (local.isoformat(), int(due.timestamp()), id),
        )

    def delete(self, id: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM reminders WHERE id = ?", (id,))
