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

"""Persistent ride log for planned missions and post-ride feedback.

The log is deliberately local-first: it uses the standard-library ``sqlite3``
module and never contacts a remote service. Every ride is scoped to a local
account so the Ride Log and the rider knowledge derived from it stay private to
that account. The Langfuse correlation happens in ``app_observability`` once a
feedback row has been stored.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any, Mapping

from bikescout.local_db import (  # noqa: F401 - re-exported for tests and callers
    DB_PATH_ENV,
    DEFAULT_DB_PATH,
    connect,
    database_path,
)

ROUTE_FIT_SCORES = {
    "matched": 1.0,
    "close": 0.5,
    "missed": 0.0,
}
ROUTE_FIT_OPTIONS = tuple(ROUTE_FIT_SCORES)
CONDITION_OPTIONS = ("as_forecast", "mixed", "off")
FUELING_OPTIONS = ("right", "close", "wrong")
EFFORT_OPTIONS = ("too_easy", "right", "too_hard")
DISTANCE_FIT_OPTIONS = ("too_short", "right", "too_long")
BATTERY_FIT_OPTIONS = ("less", "as_planned", "more")
BATTERY_FIT_FACTORS = {
    "less": 0.85,
    "as_planned": 1.0,
    "more": 1.2,
}
MUD_ACTUAL_OPTIONS = ("dry", "damp", "muddy", "very_muddy")
MUD_ACTUAL_INDEX = {
    "dry": 0.0,
    "damp": 0.35,
    "muddy": 0.65,
    "very_muddy": 1.0,
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _json_load(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def save_ride(
    *,
    prompt: str,
    briefing: str,
    result: Mapping[str, Any],
    user_id: int | None = None,
    raw_args: Mapping[str, Any] | None = None,
    effective_args: Mapping[str, Any] | None = None,
    trace_id: str | None = None,
    session_id: str | None = None,
    model: str | None = None,
    location_name: str | None = None,
    target_date: str | None = None,
    bike_type: str | None = None,
    route_mode: str | None = None,
    verdict: str | None = None,
    warnings: Any = None,
) -> int:
    """Store a planned ride and return its new row id.

    ``user_id`` scopes the ride to a local account. It stays optional only for
    migrations and low-level tests; the Streamlit app always supplies it.
    """
    info = result.get("info") or {}
    distance = info.get("distance_km") if isinstance(info, Mapping) else None
    ascent = info.get("ascent_m") if isinstance(info, Mapping) else None
    difficulty = info.get("difficulty") if isinstance(info, Mapping) else None
    warning_list = (
        warnings
        if isinstance(warnings, list)
        else result.get("warnings")
        if isinstance(result.get("warnings"), list)
        else []
    )

    connection = connect()
    try:
        cursor = connection.execute(
            """
            INSERT INTO rides (
                user_id, created_at, trace_id, session_id, model, prompt, briefing,
                location_name, target_date, bike_type, route_mode, distance_km,
                ascent_m, difficulty, verdict, warnings_json, raw_args_json,
                effective_args_json, result_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                _now(),
                trace_id,
                session_id,
                model,
                prompt,
                briefing,
                location_name,
                target_date,
                bike_type,
                route_mode,
                distance,
                ascent,
                difficulty,
                verdict,
                _json_dump(warning_list),
                _json_dump(dict(raw_args or {})),
                _json_dump(dict(effective_args or {})),
                _json_dump(dict(result)),
            ),
        )
        connection.commit()
        ride_id = cursor.lastrowid
        if ride_id is None:
            raise RuntimeError("Ride log insert did not return an id")
        return int(ride_id)
    finally:
        connection.close()


def list_rides(limit: int = 30, user_id: int | None = None) -> list[dict[str, Any]]:
    """Return recent rides with a small summary and the feedback rating."""
    query = """
        SELECT
            r.id, r.created_at, r.location_name, r.target_date, r.bike_type,
            r.route_mode, r.distance_km, r.ascent_m, r.difficulty, r.verdict,
            r.trace_id, f.rating AS user_rating
        FROM rides AS r
        LEFT JOIN ride_feedback AS f ON f.ride_id = r.id
    """
    params: list[Any] = []
    if user_id is not None:
        query += " WHERE r.user_id = ?"
        params.append(user_id)
    query += " ORDER BY r.id DESC LIMIT ?"
    params.append(max(1, limit))

    connection = connect()
    try:
        rows = connection.execute(query, params).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def get_ride(ride_id: int, user_id: int | None = None) -> dict[str, Any] | None:
    """Return one stored ride, including the decoded result payload."""
    connection = connect()
    try:
        if user_id is None:
            row = connection.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
        else:
            row = connection.execute(
                "SELECT * FROM rides WHERE id = ? AND user_id = ?",
                (ride_id, user_id),
            ).fetchone()
        if row is None:
            return None
        return _decode_ride_row(row)
    finally:
        connection.close()


def verdict_accuracy_for_route_fit(route_fit: str) -> float:
    """Map the route-fit answer to a 0-1 post-ride verdict accuracy score."""
    return ROUTE_FIT_SCORES.get(route_fit, 0.0)


def save_feedback(
    ride_id: int,
    *,
    route_fit: str,
    conditions: str | None,
    fueling: str | None,
    rating: int,
    note: str | None = None,
    effort: str | None = None,
    distance_fit: str | None = None,
    battery_fit: str | None = None,
    mud_actual: str | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """Insert or replace post-ride feedback and compute the accuracy score."""
    if route_fit not in ROUTE_FIT_SCORES:
        raise ValueError(f"Unknown route fit value: {route_fit}")
    if effort is not None and effort not in EFFORT_OPTIONS:
        raise ValueError(f"Unknown effort value: {effort}")
    if distance_fit is not None and distance_fit not in DISTANCE_FIT_OPTIONS:
        raise ValueError(f"Unknown distance fit value: {distance_fit}")
    if battery_fit is not None and battery_fit not in BATTERY_FIT_OPTIONS:
        raise ValueError(f"Unknown battery fit value: {battery_fit}")
    if mud_actual is not None and mud_actual not in MUD_ACTUAL_OPTIONS:
        raise ValueError(f"Unknown mud actual value: {mud_actual}")
    if not 1 <= int(rating) <= 5:
        raise ValueError("Rating must be between 1 and 5")

    accuracy = verdict_accuracy_for_route_fit(route_fit)
    connection = connect()
    try:
        if user_id is not None:
            owned = connection.execute(
                "SELECT 1 FROM rides WHERE id = ? AND user_id = ?",
                (ride_id, user_id),
            ).fetchone()
            if owned is None:
                raise ValueError("Ride does not belong to this user")

        connection.execute(
            """
            INSERT INTO ride_feedback (
                ride_id, created_at, route_fit, conditions, fueling, effort,
                distance_fit, battery_fit, mud_actual, rating, note,
                verdict_accuracy, scores_synced
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            ON CONFLICT(ride_id) DO UPDATE SET
                created_at = excluded.created_at,
                route_fit = excluded.route_fit,
                conditions = excluded.conditions,
                fueling = excluded.fueling,
                effort = excluded.effort,
                distance_fit = excluded.distance_fit,
                battery_fit = excluded.battery_fit,
                mud_actual = excluded.mud_actual,
                rating = excluded.rating,
                note = excluded.note,
                verdict_accuracy = excluded.verdict_accuracy,
                scores_synced = 0
            """,
            (
                ride_id,
                _now(),
                route_fit,
                conditions,
                fueling,
                effort,
                distance_fit,
                battery_fit,
                mud_actual,
                int(rating),
                note or None,
                accuracy,
            ),
        )
        connection.commit()
        row = connection.execute(
            "SELECT * FROM ride_feedback WHERE ride_id = ?", (ride_id,)
        ).fetchone()
        if row is None:
            raise RuntimeError("Feedback row was not stored")
        return dict(row)
    finally:
        connection.close()


def get_feedback(ride_id: int, user_id: int | None = None) -> dict[str, Any] | None:
    """Return stored feedback for a ride, if any, optionally scoped to a user."""
    connection = connect()
    try:
        if user_id is None:
            row = connection.execute(
                "SELECT * FROM ride_feedback WHERE ride_id = ?", (ride_id,)
            ).fetchone()
        else:
            row = connection.execute(
                """
                SELECT f.*
                FROM ride_feedback AS f
                JOIN rides AS r ON r.id = f.ride_id
                WHERE f.ride_id = ? AND r.user_id = ?
                """,
                (ride_id, user_id),
            ).fetchone()
        return dict(row) if row is not None else None
    finally:
        connection.close()


def mark_scores_synced(ride_id: int, synced: bool = True, user_id: int | None = None) -> None:
    """Record whether the Langfuse scores were attached successfully."""
    connection = connect()
    try:
        if user_id is not None:
            owned = connection.execute(
                "SELECT 1 FROM rides WHERE id = ? AND user_id = ?",
                (ride_id, user_id),
            ).fetchone()
            if owned is None:
                return
        connection.execute(
            "UPDATE ride_feedback SET scores_synced = ? WHERE ride_id = ?",
            (1 if synced else 0, ride_id),
        )
        connection.commit()
    finally:
        connection.close()


def delete_ride(ride_id: int, user_id: int | None = None) -> bool:
    """Delete a stored ride and its feedback, optionally scoped to a user."""
    connection = connect()
    try:
        if user_id is None:
            cursor = connection.execute("DELETE FROM rides WHERE id = ?", (ride_id,))
        else:
            cursor = connection.execute(
                "DELETE FROM rides WHERE id = ? AND user_id = ?",
                (ride_id, user_id),
            )
        connection.commit()
        return cursor.rowcount > 0
    finally:
        connection.close()


def purge_unowned_rides() -> int:
    """Delete rides created before local accounts existed and return the count.

    The first account creation calls this so a fresh account never inherits
    another person's ride history. Feedback rows follow through ``ON DELETE
    CASCADE``.
    """
    connection = connect()
    try:
        cursor = connection.execute("DELETE FROM rides WHERE user_id IS NULL")
        connection.commit()
        return cursor.rowcount
    finally:
        connection.close()


def _decode_ride_row(row: sqlite3.Row) -> dict[str, Any]:
    ride = dict(row)
    ride["warnings"] = _json_load(ride.pop("warnings_json", None), [])
    ride["raw_args"] = _json_load(ride.pop("raw_args_json", None), {})
    ride["effective_args"] = _json_load(ride.pop("effective_args_json", None), {})
    ride["result"] = _json_load(ride.pop("result_json", None), {})
    return ride


def get_ride_export(ride_id: int, user_id: int | None = None) -> dict[str, Any] | None:
    """Return one ride with feedback, suitable for JSON export."""
    ride = get_ride(ride_id, user_id=user_id)
    if ride is None:
        return None
    feedback = get_feedback(ride_id, user_id=user_id)
    if feedback is not None:
        ride["feedback"] = feedback
    return ride


def export_rides(limit: int = 500, user_id: int | None = None) -> list[dict[str, Any]]:
    """Return recent rides with decoded payloads and feedback for export."""
    query = "SELECT * FROM rides"
    params: list[Any] = []
    if user_id is not None:
        query += " WHERE user_id = ?"
        params.append(user_id)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, limit))

    connection = connect()
    try:
        rows = connection.execute(query, params).fetchall()
        ride_ids = [int(row["id"]) for row in rows]
        feedback_by_id: dict[int, dict[str, Any]] = {}
        if ride_ids:
            placeholders = ",".join("?" for _ in ride_ids)
            feedback_rows = connection.execute(
                f"SELECT * FROM ride_feedback WHERE ride_id IN ({placeholders})",
                ride_ids,
            ).fetchall()
            feedback_by_id = {
                int(feedback["ride_id"]): dict(feedback) for feedback in feedback_rows
            }
    finally:
        connection.close()

    exported: list[dict[str, Any]] = []
    for row in rows:
        ride = _decode_ride_row(row)
        feedback = feedback_by_id.get(int(ride["id"]))
        if feedback is not None:
            ride["feedback"] = feedback
        exported.append(ride)
    return exported
