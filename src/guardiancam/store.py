import os
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

OUTCOMES = {
    "fall": frozenset({"confirmed_fall", "false_alarm"}),
    "intrusion": frozenset({"checked", "false_alarm"}),
}


class EventNotFoundError(Exception):
    pass


class ReviewConflictError(Exception):
    pass


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL CHECK(type IN ('fall', 'intrusion')),
                detected_at TEXT NOT NULL,
                zone_name TEXT NOT NULL,
                reason TEXT NOT NULL,
                source TEXT NOT NULL CHECK(source IN ('sample', 'mp4')),
                video_seconds REAL,
                review_status TEXT NOT NULL DEFAULT 'pending',
                outcome TEXT,
                acknowledged_by TEXT,
                resolved_by TEXT,
                updated_at TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                camera_name TEXT
            )""")
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(events)")}
            if "camera_name" not in columns:
                connection.execute("ALTER TABLE events ADD COLUMN camera_name TEXT")

            connection.execute("""CREATE TABLE IF NOT EXISTS camera (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                name TEXT NOT NULL,
                zone_name TEXT NOT NULL,
                guard_start TEXT NOT NULL,
                guard_end TEXT NOT NULL
            )""")
            connection.execute(
                """INSERT INTO camera (id, name, zone_name, guard_start, guard_end)
                VALUES (1, ?, ?, '22:00', '05:00') ON CONFLICT(id) DO NOTHING""",
                ("Camera số 1", "Phòng khách"),
            )
            connection.execute("""CREATE TABLE IF NOT EXISTS camera_feeds (
                mode TEXT PRIMARY KEY CHECK(mode IN ('fall', 'intrusion')),
                name TEXT NOT NULL,
                zone_name TEXT NOT NULL,
                guard_start TEXT NOT NULL,
                guard_end TEXT NOT NULL
            )""")
            legacy = connection.execute("SELECT * FROM camera WHERE id = 1").fetchone()
            room = legacy["name"] if legacy["name"] != "Camera số 1" else "Phòng khách"
            room_zone = legacy["zone_name"] if legacy["zone_name"] != "Phòng khách" else "Trong nhà"
            hours = (legacy["guard_start"], legacy["guard_end"])
            connection.executemany(
                """INSERT INTO camera_feeds (mode, name, zone_name, guard_start, guard_end)
                VALUES (?, ?, ?, ?, ?) ON CONFLICT(mode) DO NOTHING""",
                (("fall", room, room_zone, *hours), ("intrusion", "Cửa trước", "Ngoài nhà", *hours)),
            )

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def list_events(self):
        with self.connect() as connection:
            rows = connection.execute("SELECT * FROM events ORDER BY detected_at DESC, id DESC").fetchall()
        return [dict(row) for row in rows]

    def get_event(self, event_id: str):
        with self.connect() as connection:
            return dict(self._find(connection, event_id))

    def get_camera(self):
        with self.connect() as connection:
            return dict(
                connection.execute("SELECT name, zone_name, guard_start, guard_end FROM camera WHERE id = 1").fetchone()
            )

    def save_camera(self, *, name: str, zone_name: str, guard_start: str, guard_end: str):
        with self.connect() as connection:
            row = connection.execute(
                """UPDATE camera SET name = ?, zone_name = ?, guard_start = ?, guard_end = ? WHERE id = 1
                RETURNING name, zone_name, guard_start, guard_end""",
                (name, zone_name, guard_start, guard_end),
            ).fetchone()
            return dict(row)

    def list_camera_feeds(self):
        with self.connect() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM camera_feeds ORDER BY mode")]

    def get_camera_feed(self, mode: str):
        with self.connect() as connection:
            return dict(connection.execute("SELECT * FROM camera_feeds WHERE mode = ?", (mode,)).fetchone())

    def save_camera_feed(self, mode: str, *, name: str, zone_name: str, guard_start: str, guard_end: str):
        with self.connect() as connection:
            row = connection.execute(
                """UPDATE camera_feeds SET name = ?, zone_name = ?, guard_start = ?, guard_end = ?
                WHERE mode = ? RETURNING *""",
                (name, zone_name, guard_start, guard_end, mode),
            ).fetchone()
            return dict(row)

    def add_event(self, *, event_id, kind, detected_at, zone, reason, source, video_seconds=None, camera_name=None):
        with self.connect() as connection:
            connection.execute(
                """INSERT INTO events (
                    id, type, detected_at, zone_name, reason, source, video_seconds, updated_at, camera_name
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING""",
                (
                    event_id,
                    kind,
                    detected_at.astimezone(UTC).isoformat(),
                    zone,
                    reason,
                    source,
                    video_seconds,
                    datetime.now(UTC).isoformat(),
                    camera_name,
                ),
            )
            return dict(self._find(connection, event_id))

    def review(self, event_id: str, actor: str, outcome: str | None = None):
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            event = self._find(connection, event_id)
            status = event["review_status"]
            if outcome is None:
                if status != "pending":
                    return dict(event)
                changes = ("acknowledged", actor, None, None)
            else:
                if outcome not in OUTCOMES[event["type"]]:
                    raise ValueError("Kết quả không phù hợp với loại cảnh báo.")
                if status == "closed" and event["outcome"] == outcome:
                    return dict(event)
                if status != "acknowledged":
                    raise ReviewConflictError
                changes = ("closed", event["acknowledged_by"], actor, outcome)
            connection.execute(
                """UPDATE events SET review_status = ?, acknowledged_by = ?, resolved_by = ?,
                    outcome = ?, updated_at = ?, version = version + 1 WHERE id = ?""",
                (*changes, datetime.now(UTC).isoformat(), event_id),
            )
            return dict(self._find(connection, event_id))

    @staticmethod
    def _find(connection, event_id):
        row = connection.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if row is None:
            raise EventNotFoundError
        return row


def open_store():
    return Store(Path(os.getenv("GUARDIANCAM_DB", "data/guardiancam.sqlite")))
