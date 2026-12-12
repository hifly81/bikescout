# BikeScout - Tactical Intelligence for Cyclists
# Copyright (C) 2026 hifly81 (https://github.com/hifly81/bikescout)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""Shared local SQLite storage for accounts, rides and rider knowledge.

The database is deliberately local-first: standard-library ``sqlite3`` only,
no remote service. ``connect()`` owns schema creation and the small, additive
migrations required by existing installations.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

DB_PATH_ENV = "BIKESCOUT_RIDE_LOG_PATH"
DEFAULT_DB_PATH = Path.home() / ".bikescout" / "ride_log.sqlite"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    knowledge_enabled INTEGER NOT NULL DEFAULT 1,
    knowledge_reset_at TEXT,
    knowledge_disabled_keys TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS rides (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    created_at TEXT NOT NULL,
    trace_id TEXT,
    session_id TEXT,
    model TEXT,
    prompt TEXT NOT NULL,
    briefing TEXT,
    location_name TEXT,
    target_date TEXT,
    bike_type TEXT,
    route_mode TEXT,
    distance_km REAL,
    ascent_m REAL,
    difficulty TEXT,
    verdict TEXT,
    warnings_json TEXT,
    raw_args_json TEXT,
    effective_args_json TEXT,
    result_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ride_feedback (
    ride_id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    route_fit TEXT NOT NULL,
    conditions TEXT,
    fueling TEXT,
    effort TEXT,
    distance_fit TEXT,
    battery_fit TEXT,
    mud_actual TEXT,
    rating INTEGER NOT NULL,
    note TEXT,
    verdict_accuracy REAL NOT NULL,
    scores_synced INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (ride_id) REFERENCES rides(id) ON DELETE CASCADE
);
"""


def database_path() -> Path:
    """Return the configured SQLite path, allowing tests to isolate the store."""
    override = os.getenv(DB_PATH_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return DEFAULT_DB_PATH


def _ensure_column(
    connection: sqlite3.Connection, table: str, column: str, definition: str
) -> None:
    """Add a column when an older database predates it."""
    columns = {
        str(row["name"]) for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if column not in columns:
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open the local database, apply the schema and return the connection."""
    db_path = path or database_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(_SCHEMA)

    # Additive migrations for databases created before user accounts existed.
    _ensure_column(connection, "rides", "user_id", "INTEGER")
    _ensure_column(connection, "ride_feedback", "effort", "TEXT")
    _ensure_column(connection, "ride_feedback", "distance_fit", "TEXT")
    _ensure_column(connection, "ride_feedback", "battery_fit", "TEXT")
    _ensure_column(connection, "ride_feedback", "mud_actual", "TEXT")
    _ensure_column(connection, "users", "knowledge_enabled", "INTEGER NOT NULL DEFAULT 1")
    _ensure_column(connection, "users", "knowledge_reset_at", "TEXT")
    _ensure_column(
        connection,
        "users",
        "knowledge_disabled_keys",
        "TEXT NOT NULL DEFAULT '[]'",
    )

    connection.execute("CREATE INDEX IF NOT EXISTS idx_rides_user_id ON rides(user_id, id DESC)")
    connection.commit()

    try:
        os.chmod(db_path, 0o600)
    except OSError:
        # Best effort: some filesystems do not support POSIX permissions.
        pass

    return connection
