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

"""Deterministic rider calibration from stored rides and post-ride feedback.

This is the "Level A" learning layer: no model weights are tuned. Each account
accumulates feedback rows, and this module turns them into a small, explainable
set of planner defaults. Every value carries a rationale and sample size, and
the planner prompt treats explicit user requests as authoritative.

Calibration is account-wide by default, then refined per bike type and per
ride area. Climb-heavy feedback (roughly 20 m of ascent per kilometre or more)
gets extra weight when it reports a ride as too hard or too long, because the
same distance can feel very different on a flat route and on a mountain loop.
"""

from __future__ import annotations

import json
import math
import os
import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Mapping

from bikescout.auth import get_user
from bikescout.local_db import connect, database_path
from bikescout.ride_log import (
    BATTERY_FIT_FACTORS,
    CONDITION_OPTIONS,
    DISTANCE_FIT_OPTIONS,
    EFFORT_OPTIONS,
    MUD_ACTUAL_INDEX,
)
from bikescout.tools.gonogo import apply_ground_truth_bias as apply_gonogo_ground_truth
from bikescout.tools.mud import apply_ground_truth_bias

MIN_CALIBRATION_SAMPLES = 2
MIN_FITNESS_SAMPLES = 3
MIN_CONTEXT_SAMPLES = 2
MIN_ZONE_SAMPLES = 3
MAX_FEEDBACK_ROWS = 40
SWEAT_RATE_STEP_ML = 50.0
CLIMB_RATIO_THRESHOLD_M_PER_KM = 20.0
MUD_GROUND_TRUTH_THRESHOLD = 0.2
TERRAIN_MATCH_RADIUS_KM = 10.0
KNOWLEDGE_USER_ENV = "BIKESCOUT_USER"
EARTH_RADIUS_KM = 6371.0088
MUD_LABEL_INDEX = {
    "low": 0.2,
    "medium": 0.45,
    "high": 0.75,
    "extreme": 1.0,
}
OFFROAD_BIKE_TYPES = frozenset({"mtb", "gravel", "enduro", "e-mtb"})

KNOWLEDGE_KEYS = (
    "complexity",
    "distance_flex_percent",
    "fitness_level",
    "climb_sensitivity",
    "sweat_rate_ml_per_hour",
    "mud_sensitivity",
    "battery_drain_factor",
    "mud_ground_truth",
)

# Only keys that are real planner arguments may be filled deterministically.
# The remaining values are explanatory guidance for the prompt.
KNOWLEDGE_DEFAULT_KEYS = (
    "complexity",
    "distance_flex_percent",
    "fitness_level",
)

EFFORT_COMPLEXITY_DELTA = {"too_easy": 1, "right": 0, "too_hard": -1}
DISTANCE_EFFORT_SIGNAL = {"too_short": 1, "right": 0, "too_long": -1}
MUD_SENSITIVITY_LABELS = {
    "high": "expect worse-than-forecast terrain: plan conservatively",
    "normal": "forecast accuracy is mixed: keep the current caution",
    "low": "forecasts have held up: standard mud caution is enough",
}
CLIMB_SENSITIVITY_LABELS = {
    "high": "hilly routes tend to feel too hard: keep climb load modest unless asked",
    "normal": "feedback on hilly routes is mixed: keep the current caution",
    "low": "hilly routes have been handled well: climb load is not a limiting factor",
}
MUD_GROUND_TRUTH_LABELS = {
    "dry": "drier than forecast: the forecast may be pessimistic here",
    "normal": "close to forecast",
    "wet": "wetter than forecast: treat mud risk as a lower bound and lower confidence",
}


_ACTIVE_USER: ContextVar[int | None] = ContextVar("bikescout_active_user", default=None)
_ACTIVE_ZONE: ContextVar[str | None] = ContextVar("bikescout_active_zone", default=None)


def set_active_knowledge_user(user_id: int | None, *, zone: Any = None) -> None:
    """Bind the local account (and optional area) used by tool-level calibration."""
    _ACTIVE_USER.set(int(user_id) if user_id is not None else None)
    set_active_knowledge_zone(zone)


def set_active_knowledge_zone(zone: Any) -> None:
    """Set the current area hint; ``None`` clears it."""
    text_value = str(zone or "").strip()
    _ACTIVE_ZONE.set(text_value or None)


def active_knowledge_zone() -> str | None:
    """Return the area hint set by the Streamlit app for the current run."""
    return _ACTIVE_ZONE.get()


def resolve_knowledge_user() -> int | None:
    """Resolve which local account the MCP tools should calibrate from.

    The Streamlit app binds its signed-in account explicitly. A standalone MCP
    server falls back to the ``BIKESCOUT_USER`` environment variable, then to
    the only account in the local database. Multiple unbound accounts are
    ambiguous, so no calibration is applied.
    """
    active = _ACTIVE_USER.get()
    if active is not None:
        return active

    if not database_path().exists():
        return None

    username = os.getenv(KNOWLEDGE_USER_ENV, "").strip().casefold()
    connection = connect()
    try:
        if username:
            row = connection.execute(
                "SELECT id FROM users WHERE username = ?", (username,)
            ).fetchone()
            return int(row["id"]) if row is not None else None
        rows = connection.execute("SELECT id FROM users ORDER BY id LIMIT 2").fetchall()
    finally:
        connection.close()
    if len(rows) != 1:
        return None
    return int(rows[0]["id"])


@dataclass(frozen=True)
class KnowledgeEntry:
    """One learned planner default with its explanation."""

    label: str
    value: Any
    rationale: str
    sample_size: int


@dataclass(frozen=True)
class RiderKnowledge:
    """Explainable calibration for one local account.

    ``entries`` holds account-wide values. ``bike_entries`` and ``zone_entries``
    hold refinements that only apply when the planner knows the bike type or
    the ride area. ``terrain_entries`` holds area/soil ground-truth refinements
    for mud, keyed as ``"<area>|<soil>"``. Context-specific values win over
    account-wide ones, and the account-wide value remains the fallback when a
    context has too few samples.
    """

    enabled: bool
    sample_size: int
    entries: Mapping[str, KnowledgeEntry]
    bike_entries: Mapping[str, Mapping[str, KnowledgeEntry]] = field(default_factory=dict)
    zone_entries: Mapping[str, Mapping[str, KnowledgeEntry]] = field(default_factory=dict)
    terrain_entries: Mapping[str, Mapping[str, KnowledgeEntry]] = field(default_factory=dict)
    terrain_centroids: Mapping[str, tuple[float, float]] = field(default_factory=dict)
    disabled_keys: frozenset[str] = field(default_factory=frozenset)

    def value(self, key: str) -> Any:
        entry = self.entries.get(key)
        return entry.value if entry is not None else None

    def key_enabled(self, key: str) -> bool:
        """Return whether one learned value is allowed to influence plans."""
        return key not in self.disabled_keys

    def resolved_entry(
        self,
        key: str,
        *,
        bike_type: str | None = None,
        zone: str | None = None,
    ) -> KnowledgeEntry | None:
        """Resolve one key with bike and area refinements, if any."""
        entry = self.entries.get(key)
        bike_key = _bike_key(bike_type)
        if bike_key is not None:
            bike_entry = self.bike_entries.get(bike_key, {}).get(key)
            if bike_entry is not None:
                entry = bike_entry
        zone_name = zone_key(zone)
        if zone_name is not None:
            zone_entry = self.zone_entries.get(zone_name, {}).get(key)
            if zone_entry is not None:
                entry = zone_entry
        return entry

    def resolved_entries(
        self,
        *,
        bike_type: str | None = None,
        zone: str | None = None,
    ) -> dict[str, KnowledgeEntry]:
        """Return account-wide entries with the relevant context overlaid."""
        resolved = dict(self.entries)
        bike_key = _bike_key(bike_type)
        if bike_key is not None:
            resolved.update(self.bike_entries.get(bike_key, {}))
        zone_name = zone_key(zone)
        if zone_name is not None:
            resolved.update(self.zone_entries.get(zone_name, {}))
        return resolved

    def for_context(
        self,
        *,
        bike_type: str | None = None,
        zone: str | None = None,
    ) -> RiderKnowledge:
        """Return a flattened view for one bike type and area."""
        return RiderKnowledge(
            enabled=self.enabled,
            sample_size=self.sample_size,
            entries=self.resolved_entries(bike_type=bike_type, zone=zone),
            disabled_keys=self.disabled_keys,
        )

    def active_value(
        self,
        key: str,
        *,
        bike_type: str | None = None,
        zone: str | None = None,
    ) -> Any:
        """Return a value only while calibration and the key are enabled."""
        if not self.enabled or not self.key_enabled(key):
            return None
        entry = self.resolved_entry(key, bike_type=bike_type, zone=zone)
        return entry.value if entry is not None else None

    def has_signal(
        self,
        *,
        bike_type: str | None = None,
        zone: str | None = None,
    ) -> bool:
        if not self.enabled:
            return False
        return any(
            self.key_enabled(key) for key in self.resolved_entries(bike_type=bike_type, zone=zone)
        )

    def as_prompt_block(
        self,
        *,
        bike_type: str | None = None,
        zone: str | None = None,
    ) -> str | None:
        """Render a compact prompt block, or ``None`` when nothing is learned."""
        if not self.enabled:
            return None
        entries = self.resolved_entries(bike_type=bike_type, zone=zone)
        lines = [
            "Learned rider defaults from past rides. Use them only as defaults;",
            "any explicit request in the conversation overrides them.",
        ]
        scope: list[str] = []
        if _bike_key(bike_type) is not None:
            scope.append(f"{_bike_key(bike_type)} bike")
        if zone_key(zone) is not None:
            scope.append(f"area {zone_key(zone)}")
        if scope:
            lines.append(
                f"Context: {', '.join(scope)}. Context-specific values override "
                "account-wide defaults."
            )
        value_lines: list[str] = []
        for key in KNOWLEDGE_KEYS:
            entry = entries.get(key)
            if entry is None or not self.key_enabled(key):
                continue
            if key == "battery_drain_factor" and not _is_ebike_type(bike_type):
                continue
            value_lines.append(
                f"- {entry.label}: {format_knowledge_value(key, entry.value)} ({entry.rationale})"
            )
        value_lines.extend(self._terrain_prompt_lines(bike_type=bike_type, zone=zone))
        if not value_lines:
            return None
        lines.extend(value_lines)
        return "\n".join(lines)

    def _terrain_prompt_lines(
        self,
        *,
        bike_type: str | None = None,
        zone: str | None = None,
    ) -> list[str]:
        """Render area/soil mud ground truth for the mission's area."""
        area = zone_key(zone)
        if area is None or not _is_offroad_type(bike_type):
            return []
        lines: list[str] = []
        for terrain, scoped in sorted(self.terrain_entries.items()):
            area_name, _, soil = terrain.partition("|")
            if area_name != area:
                continue
            entry = scoped.get("mud_ground_truth")
            if entry is None or not self.key_enabled("mud_ground_truth"):
                continue
            lines.append(
                f"- Mud ground truth, {area_name} / {soil}: "
                f"{format_knowledge_value('mud_ground_truth', entry.value)} "
                f"({entry.rationale})"
            )
        return lines


def format_knowledge_value(key: str, value: Any) -> str:
    if key == "distance_flex_percent":
        return f"{int(value)}%"
    if key == "complexity":
        return f"{int(value)}/5"
    if key == "sweat_rate_ml_per_hour":
        return f"{int(round(float(value)))} ml/h"
    if key == "battery_drain_factor":
        delta = _round_half_up((float(value) - 1.0) * 100)
        if delta == 0:
            return "matches plan"
        return f"{delta:+d}% vs plan"
    if key == "mud_ground_truth":
        return MUD_GROUND_TRUTH_LABELS.get(str(value), str(value))
    if key in {"mud_sensitivity", "climb_sensitivity"}:
        return str(value)
    return str(value)


def zone_key(location_name: Any) -> str | None:
    """Derive a stable, human-readable area key from a stored location name.

    Geocoder display names usually start with the locality or area
    (``"Colli Euganei, Province of Padua, Veneto, Italy"``), so the first
    comma-separated component is a good local-first key. It is deliberately
    conservative: too-short or empty names do not create a context.
    """
    text = str(location_name or "").strip()
    if not text:
        return None
    primary = text.split(",")[0].strip().casefold()
    primary = re.sub(r"\s+", " ", primary)
    return primary if len(primary) >= 3 else None


def _bike_key(bike_type: Any) -> str | None:
    text = str(bike_type or "").strip().casefold()
    aliases = {"emtb": "e-mtb", "e_mtb": "e-mtb", "e mtb": "e-mtb"}
    text = aliases.get(text, text)
    return text or None


def _is_ebike_type(bike_type: Any) -> bool:
    key = _bike_key(bike_type) or ""
    return key == "e-mtb" or key == "e-bike" or "ebike" in key or "electric" in key


def _ride_is_ebike(row: Mapping[str, Any]) -> bool:
    if _is_ebike_type(row.get("bike_type")):
        return True
    for source in ("raw_args", "effective_args"):
        args = row.get(source)
        if not isinstance(args, Mapping):
            continue
        if _is_ebike_type(args.get("bike_type")) or args.get("is_ebike") is True:
            return True
    return False


def _is_offroad_type(bike_type: Any) -> bool:
    key = _bike_key(bike_type)
    if key is None:
        # The planner defaults to MTB when the discipline is unknown.
        return True
    return key in OFFROAD_BIKE_TYPES


def _planned_mud(row: Mapping[str, Any]) -> Mapping[str, Any] | None:
    result = row.get("result")
    if not isinstance(result, Mapping):
        return None
    conditions = result.get("conditions")
    if not isinstance(conditions, Mapping):
        return None
    mud = conditions.get("mud_risk")
    return mud if isinstance(mud, Mapping) else None


def _planned_mud_label(row: Mapping[str, Any]) -> str | None:
    mud = _planned_mud(row)
    if mud is None:
        return None
    tactical = mud.get("tactical_analysis")
    if not isinstance(tactical, Mapping):
        return None
    label = str(tactical.get("mud_risk_score") or "").strip().lower()
    return label if label in MUD_LABEL_INDEX else None


def _planned_mud_soil(row: Mapping[str, Any]) -> str | None:
    mud = _planned_mud(row)
    if mud is None:
        return None
    tactical = mud.get("tactical_analysis")
    if isinstance(tactical, Mapping):
        surface = str(tactical.get("surface_type") or "").strip().casefold()
        if surface:
            return surface
    environment = mud.get("environmental_context")
    if isinstance(environment, Mapping):
        drainage = str(environment.get("soil_drainage_class") or "").strip().casefold()
        if drainage:
            return drainage
    return None


def terrain_key(row: Mapping[str, Any]) -> str | None:
    """Return the ``"<area>|<soil>"`` key used for mud ground truth."""
    area = zone_key(row.get("location_name"))
    soil = _planned_mud_soil(row)
    if area is None or soil is None:
        return None
    return f"{area}|{soil}"


def _finite_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _row_coordinates(row: Mapping[str, Any]) -> tuple[float, float] | None:
    """Return the stored request coordinates for a ride, when available."""
    for source in ("effective_args", "raw_args"):
        args = row.get(source)
        if not isinstance(args, Mapping):
            continue
        latitude = _finite_float(args.get("latitude"))
        longitude = _finite_float(args.get("longitude"))
        if latitude is None or longitude is None:
            continue
        if -90.0 <= latitude <= 90.0 and -180.0 <= longitude <= 180.0:
            return latitude, longitude
    return None


def _group_centroid(rows: list[dict[str, Any]]) -> tuple[float, float] | None:
    coordinates = [coordinate for row in rows if (coordinate := _row_coordinates(row)) is not None]
    if not coordinates:
        return None
    count = len(coordinates)
    return (
        sum(latitude for latitude, _ in coordinates) / count,
        sum(longitude for _, longitude in coordinates) / count,
    )


def _haversine_km(lat_a: float, lon_a: float, lat_b: float, lon_b: float) -> float:
    lat_a_r, lon_a_r, lat_b_r, lon_b_r = (
        math.radians(lat_a),
        math.radians(lon_a),
        math.radians(lat_b),
        math.radians(lon_b),
    )
    delta_lat = lat_b_r - lat_a_r
    delta_lon = lon_b_r - lon_a_r
    haversine = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat_a_r) * math.cos(lat_b_r) * math.sin(delta_lon / 2) ** 2
    )
    return 2 * math.asin(math.sqrt(min(1.0, haversine))) * EARTH_RADIUS_KM


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _round_half_up(value: float) -> int:
    return int(value + 0.5) if value >= 0 else -int(-value + 0.5)


def _json_load(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if not isinstance(value, str) or not value:
        return {}
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return dict(decoded) if isinstance(decoded, Mapping) else {}


def _positive_number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        if number > 0:
            return number
    return None


def _climb_ratio(row: Mapping[str, Any]) -> float | None:
    """Return ascent metres per kilometre when both values are usable."""
    distance = _positive_number(row.get("distance_km"))
    ascent = row.get("ascent_m")
    if distance is None or not isinstance(ascent, (int, float)) or isinstance(ascent, bool):
        return None
    if float(ascent) < 0:
        return None
    return float(ascent) / distance


def _is_hilly(row: Mapping[str, Any]) -> bool:
    ratio = _climb_ratio(row)
    return ratio is not None and ratio >= CLIMB_RATIO_THRESHOLD_M_PER_KM


def _complexity_from_difficulty(difficulty: Any) -> int | None:
    text = str(difficulty or "").strip().lower()
    if not text:
        return None
    if "very hard" in text or "extreme" in text or "severe" in text:
        return 5
    if "hard" in text:
        return 4
    if "moderate" in text or "medium" in text:
        return 3
    if "easy" in text:
        return 2
    return None


def _ride_complexity(row: Mapping[str, Any]) -> int | None:
    for source in ("raw_args", "effective_args"):
        args = row.get(source)
        if isinstance(args, Mapping):
            candidate = args.get("complexity")
            if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
                return int(_clamp(float(candidate), 1, 5))
    return _complexity_from_difficulty(row.get("difficulty"))


def _ride_sweat_rate(row: Mapping[str, Any]) -> float | None:
    for source in ("raw_args", "effective_args"):
        args = row.get(source)
        if isinstance(args, Mapping):
            candidate = args.get("sweat_rate_ml_per_hour")
            if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
                return float(candidate)
    return None


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _load_feedback_rows(user_id: int, reset_at: str | None) -> list[dict[str, Any]]:
    """Return recent feedback rows for an account, honouring a reset cutoff."""
    connection = connect()
    try:
        rows = connection.execute(
            """
            SELECT
                r.id, r.bike_type, r.difficulty, r.distance_km, r.ascent_m,
                r.location_name, r.raw_args_json, r.effective_args_json,
                r.result_json, f.created_at AS feedback_at, f.route_fit, f.conditions,
                f.fueling, f.effort, f.distance_fit, f.battery_fit, f.mud_actual, f.rating
            FROM ride_feedback AS f
            JOIN rides AS r ON r.id = f.ride_id
            WHERE r.user_id = ?
            ORDER BY f.created_at DESC, r.id DESC
            LIMIT ?
            """,
            (user_id, MAX_FEEDBACK_ROWS),
        ).fetchall()
    finally:
        connection.close()

    result: list[dict[str, Any]] = []
    for row in rows:
        feedback_at = str(row["feedback_at"] or "")
        if reset_at and feedback_at and feedback_at < reset_at:
            continue
        result.append(
            {
                "id": int(row["id"]),
                "bike_type": row["bike_type"],
                "difficulty": row["difficulty"],
                "distance_km": row["distance_km"],
                "ascent_m": row["ascent_m"],
                "location_name": row["location_name"],
                "raw_args": _json_load(row["raw_args_json"]),
                "effective_args": _json_load(row["effective_args_json"]),
                "result": _json_load(row["result_json"]),
                "feedback_at": feedback_at,
                "route_fit": row["route_fit"],
                "conditions": row["conditions"],
                "fueling": row["fueling"],
                "effort": row["effort"],
                "distance_fit": row["distance_fit"],
                "battery_fit": row["battery_fit"],
                "mud_actual": row["mud_actual"],
                "rating": row["rating"],
            }
        )
    return result


def _complexity_entry(
    rows: list[dict[str, Any]], *, min_samples: int = MIN_CALIBRATION_SAMPLES
) -> KnowledgeEntry | None:
    targets: list[int] = []
    hilly_penalized = 0
    for row in rows:
        base = _ride_complexity(row)
        if base is None:
            continue
        effort = str(row.get("effort") or "")
        delta = EFFORT_COMPLEXITY_DELTA.get(effort, 0)
        if effort == "too_hard" and _is_hilly(row):
            delta -= 1
            hilly_penalized += 1
        targets.append(_round_half_up(_clamp(base + delta, 1, 5)))
    if len(targets) < min_samples:
        return None
    average = sum(targets) / len(targets)
    value = _round_half_up(_clamp(average, 1, 5))
    rationale = (
        f"planned difficulty plus effort feedback on {len(targets)} rides averages {average:.2f}/5"
    )
    if hilly_penalized:
        rationale += (
            f"; {hilly_penalized} hilly ride(s) above "
            f"{CLIMB_RATIO_THRESHOLD_M_PER_KM:.0f} m/km were rated too hard and weighted down"
        )
    return KnowledgeEntry(
        label="Preferred difficulty",
        value=value,
        rationale=rationale,
        sample_size=len(targets),
    )


def _distance_flex_entry(
    rows: list[dict[str, Any]], *, min_samples: int = MIN_CALIBRATION_SAMPLES
) -> KnowledgeEntry | None:
    fits = [
        str(row["distance_fit"]) for row in rows if row.get("distance_fit") in DISTANCE_FIT_OPTIONS
    ]
    if len(fits) < min_samples:
        return None
    matched = fits.count("right")
    value = _round_half_up(_clamp((1 - matched / len(fits)) * 20, 0, 20))
    hilly_long = sum(1 for row in rows if row.get("distance_fit") == "too_long" and _is_hilly(row))
    if hilly_long >= MIN_CALIBRATION_SAMPLES:
        value = _round_half_up(_clamp(value + 5, 0, 20))
    rationale = (
        f"{matched} of {len(fits)} recent rides matched the planned distance; "
        f"tolerance set to {value}%"
    )
    if hilly_long:
        rationale += (
            f"; {hilly_long} hilly ride(s) above "
            f"{CLIMB_RATIO_THRESHOLD_M_PER_KM:.0f} m/km were rated too long"
        )
    return KnowledgeEntry(
        label="Distance tolerance",
        value=value,
        rationale=rationale,
        sample_size=len(fits),
    )


def _fitness_entry(
    rows: list[dict[str, Any]], *, min_samples: int = MIN_FITNESS_SAMPLES
) -> KnowledgeEntry | None:
    signals: list[int] = []
    hilly_negative = 0
    for row in rows:
        hilly = _is_hilly(row)
        effort = str(row.get("effort") or "")
        if effort in EFFORT_OPTIONS:
            signal = EFFORT_COMPLEXITY_DELTA.get(effort, 0)
            if hilly and signal < 0:
                signal -= 1
                hilly_negative += 1
            signals.append(signal)
        distance_fit = str(row.get("distance_fit") or "")
        if distance_fit in DISTANCE_FIT_OPTIONS:
            signal = DISTANCE_EFFORT_SIGNAL.get(distance_fit, 0)
            if hilly and signal < 0:
                signal -= 1
                hilly_negative += 1
            signals.append(signal)
    if len(signals) < min_samples:
        return None
    score = sum(signals) / len(signals)
    if score >= 0.5:
        value = "pro"
    elif score <= -0.5:
        value = "beginner"
    else:
        value = "intermediate"
    rationale = (
        f"effort and distance feedback on {len(signals)} signals averages "
        f"{score:+.2f}; level set to {value}"
    )
    if hilly_negative:
        rationale += (
            f"; {hilly_negative} negative signal(s) came from hilly rides above "
            f"{CLIMB_RATIO_THRESHOLD_M_PER_KM:.0f} m/km"
        )
    return KnowledgeEntry(
        label="Fitness level",
        value=value,
        rationale=rationale,
        sample_size=len(signals),
    )


def _climb_entry(
    rows: list[dict[str, Any]], *, min_samples: int = MIN_CALIBRATION_SAMPLES
) -> KnowledgeEntry | None:
    hilly: list[bool] = []
    for row in rows:
        if not _is_hilly(row):
            continue
        effort = str(row.get("effort") or "")
        distance_fit = str(row.get("distance_fit") or "")
        if effort not in EFFORT_OPTIONS and distance_fit not in DISTANCE_FIT_OPTIONS:
            continue
        hilly.append(effort == "too_hard" or distance_fit == "too_long")
    if len(hilly) < min_samples:
        return None
    negative = sum(hilly)
    ratio = negative / len(hilly)
    if ratio >= 0.5:
        value = "high"
    elif negative == 0:
        value = "low"
    else:
        value = "normal"
    return KnowledgeEntry(
        label="Climb sensitivity",
        value=value,
        rationale=(
            f"{negative} of {len(hilly)} feedbacked rides above "
            f"{CLIMB_RATIO_THRESHOLD_M_PER_KM:.0f} m/km were rated too hard or too long; "
            f"{CLIMB_SENSITIVITY_LABELS[value]}"
        ),
        sample_size=len(hilly),
    )


def _sweat_rate_entry(
    rows: list[dict[str, Any]], *, min_samples: int = MIN_CALIBRATION_SAMPLES
) -> KnowledgeEntry | None:
    rates: list[float] = []
    wrong_fueling = 0
    for row in rows:
        rate = _ride_sweat_rate(row)
        if rate is None:
            continue
        if not 100 <= rate <= 5000:
            continue
        rates.append(rate)
        if str(row.get("fueling") or "") == "wrong":
            wrong_fueling += 1
    if len(rates) < min_samples:
        return None
    median = _median(rates)
    adjustment = 1.10 if wrong_fueling >= MIN_CALIBRATION_SAMPLES else 1.0
    adjusted = _clamp(median * adjustment, 100, 5000)
    value = _round_half_up(adjusted / SWEAT_RATE_STEP_ML) * SWEAT_RATE_STEP_ML
    value = int(_clamp(value, 100, 5000))
    if adjustment == 1.0:
        rationale = (
            f"median of {len(rates)} planned sweat rates, rounded to {SWEAT_RATE_STEP_ML:.0f} ml/h"
        )
    else:
        rationale = (
            f"median of {len(rates)} planned sweat rates plus 10% because "
            f"{wrong_fueling} feedbacks reported nutrition or hydration off"
        )
    return KnowledgeEntry(
        label="Sweat rate",
        value=value,
        rationale=rationale,
        sample_size=len(rates),
    )


def _mud_entry(
    rows: list[dict[str, Any]], *, min_samples: int = MIN_CALIBRATION_SAMPLES
) -> KnowledgeEntry | None:
    conditions = [
        str(row["conditions"])
        for row in rows
        if str(row.get("bike_type") or "") in {"mtb", "gravel", "e-mtb", "enduro"}
        and row.get("conditions") in CONDITION_OPTIONS
    ]
    if len(conditions) < min_samples:
        return None
    off = conditions.count("off")
    ratio = off / len(conditions)
    if ratio >= 0.5:
        value = "high"
    elif off == 0:
        value = "low"
    else:
        value = "normal"
    return KnowledgeEntry(
        label="Weather and mud sensitivity",
        value=value,
        rationale=(
            f"{off} of {len(conditions)} off-road rides were worse than forecast; "
            f"{MUD_SENSITIVITY_LABELS[value]}"
        ),
        sample_size=len(conditions),
    )


def _battery_entry(
    rows: list[dict[str, Any]], *, min_samples: int = MIN_CALIBRATION_SAMPLES
) -> KnowledgeEntry | None:
    factors: list[float] = []
    for row in rows:
        if not _ride_is_ebike(row):
            continue
        factor = BATTERY_FIT_FACTORS.get(str(row.get("battery_fit") or ""))
        if factor is None:
            continue
        factors.append(factor)
    if len(factors) < min_samples:
        return None
    value = round(_clamp(_median(factors), 0.6, 1.6), 2)
    delta = _round_half_up((value - 1.0) * 100)
    if delta == 0:
        comparison = "matched the plan"
    elif delta > 0:
        comparison = f"ran {delta}% above the plan"
    else:
        comparison = f"ran {abs(delta)}% below the plan"
    return KnowledgeEntry(
        label="Battery use vs estimate",
        value=value,
        rationale=(f"median of {len(factors)} e-bike feedbacks; actual drain {comparison}"),
        sample_size=len(factors),
    )


def _mud_ground_truth_entry(
    rows: list[dict[str, Any]], *, min_samples: int = MIN_CONTEXT_SAMPLES
) -> KnowledgeEntry | None:
    """Compare explicit actual mud with the stored mud forecast for one area/soil."""
    deltas: list[float] = []
    wetter = 0
    for row in rows:
        if not _is_offroad_type(row.get("bike_type")):
            continue
        actual = MUD_ACTUAL_INDEX.get(str(row.get("mud_actual") or ""))
        label = _planned_mud_label(row)
        forecast = MUD_LABEL_INDEX.get(label) if label is not None else None
        if actual is None or forecast is None:
            continue
        delta = actual - forecast
        deltas.append(delta)
        if delta > 0:
            wetter += 1
    if len(deltas) < min_samples:
        return None
    mean = sum(deltas) / len(deltas)
    if mean >= MUD_GROUND_TRUTH_THRESHOLD:
        value = "wet"
    elif mean <= -MUD_GROUND_TRUTH_THRESHOLD:
        value = "dry"
    else:
        value = "normal"
    return KnowledgeEntry(
        label="Mud ground truth",
        value=value,
        rationale=(
            f"{wetter} of {len(deltas)} rides in this area/soil ran wetter than the forecast; "
            f"mean gap {mean:+.2f}"
        ),
        sample_size=len(deltas),
    )


def _compute_entries(rows: list[dict[str, Any]], *, min_samples: int) -> dict[str, KnowledgeEntry]:
    entries: dict[str, KnowledgeEntry] = {}
    candidates = (
        ("complexity", _complexity_entry(rows, min_samples=min_samples)),
        ("distance_flex_percent", _distance_flex_entry(rows, min_samples=min_samples)),
        (
            "fitness_level",
            _fitness_entry(rows, min_samples=max(min_samples, MIN_FITNESS_SAMPLES)),
        ),
        ("climb_sensitivity", _climb_entry(rows, min_samples=min_samples)),
        ("sweat_rate_ml_per_hour", _sweat_rate_entry(rows, min_samples=min_samples)),
        ("mud_sensitivity", _mud_entry(rows, min_samples=min_samples)),
        ("battery_drain_factor", _battery_entry(rows, min_samples=min_samples)),
    )
    for key, entry in candidates:
        if entry is not None:
            entries[key] = entry
    return entries


def _group_rows(
    rows: list[dict[str, Any]],
    key_fn: Any,
    *,
    min_rows: int,
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        key = key_fn(row)
        if key is None:
            continue
        grouped.setdefault(str(key), []).append(row)
    return {key: group for key, group in grouped.items() if len(group) >= min_rows}


def compute_user_knowledge(user_id: int) -> RiderKnowledge:
    """Aggregate one account's feedback into explainable planner defaults."""
    user = get_user(user_id)
    if user is None:
        return RiderKnowledge(enabled=False, sample_size=0, entries={})

    enabled = bool(user.get("knowledge_enabled", True))
    reset_at = user.get("knowledge_reset_at")
    raw_disabled = user.get("knowledge_disabled_keys")
    disabled_keys = (
        frozenset(str(key) for key in raw_disabled if isinstance(key, str))
        if isinstance(raw_disabled, (list, tuple, set, frozenset))
        else frozenset()
    )
    rows = _load_feedback_rows(user_id, str(reset_at) if reset_at else None)

    entries = _compute_entries(rows, min_samples=MIN_CALIBRATION_SAMPLES)
    bike_entries: dict[str, dict[str, KnowledgeEntry]] = {}
    for bike, group in _group_rows(
        rows,
        lambda row: _bike_key(row.get("bike_type")),
        min_rows=MIN_CONTEXT_SAMPLES,
    ).items():
        scoped = _compute_entries(group, min_samples=MIN_CONTEXT_SAMPLES)
        if scoped:
            bike_entries[bike] = scoped
    zone_entries: dict[str, dict[str, KnowledgeEntry]] = {}
    for zone, group in _group_rows(
        rows,
        lambda row: zone_key(row.get("location_name")),
        min_rows=MIN_ZONE_SAMPLES,
    ).items():
        scoped = _compute_entries(group, min_samples=MIN_ZONE_SAMPLES)
        if scoped:
            zone_entries[zone] = scoped
    terrain_entries: dict[str, dict[str, KnowledgeEntry]] = {}
    terrain_centroids: dict[str, tuple[float, float]] = {}
    for terrain, group in _group_rows(
        rows,
        terrain_key,
        min_rows=MIN_CONTEXT_SAMPLES,
    ).items():
        entry = _mud_ground_truth_entry(group, min_samples=MIN_CONTEXT_SAMPLES)
        if entry is None:
            continue
        terrain_entries[terrain] = {"mud_ground_truth": entry}
        centroid = _group_centroid(group)
        if centroid is not None:
            terrain_centroids[terrain] = centroid

    return RiderKnowledge(
        enabled=enabled,
        sample_size=len(rows),
        entries=entries,
        bike_entries=bike_entries,
        zone_entries=zone_entries,
        terrain_entries=terrain_entries,
        terrain_centroids=terrain_centroids,
        disabled_keys=disabled_keys,
    )


def apply_knowledge_defaults(
    args: Mapping[str, Any],
    knowledge: RiderKnowledge,
    *,
    protected: tuple[str, ...] = (),
    bike_type: str | None = None,
    zone: str | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Fill only absent planner arguments, never overriding explicit values."""
    merged = dict(args)
    applied: list[str] = []
    if not knowledge.enabled:
        return merged, applied
    context = knowledge.for_context(bike_type=bike_type, zone=zone)
    if not context.has_signal():
        return merged, applied
    for key in KNOWLEDGE_DEFAULT_KEYS:
        entry = context.entries.get(key)
        if entry is None or not context.key_enabled(key) or key in merged or key in protected:
            continue
        merged[key] = entry.value
        applied.append(key)
    return merged, applied


def _sync_mud_intelligence(result: dict[str, Any], mud: Mapping[str, Any]) -> None:
    """Keep the tactical-briefing projection aligned with an adjusted mud result."""
    info = result.get("info")
    if not isinstance(info, dict):
        return
    surface = info.get("surface_analysis")
    if not isinstance(surface, dict):
        return
    briefing = surface.get("tactical_briefing")
    if not isinstance(briefing, dict):
        return
    intelligence = briefing.get("mud_intelligence")
    tactical = mud.get("tactical_analysis")
    if not isinstance(intelligence, dict) or not isinstance(tactical, dict):
        return
    intelligence["label"] = tactical.get("mud_risk_score", intelligence.get("label"))
    traction = tactical.get("traction_risk")
    if isinstance(traction, dict):
        intelligence["traction_risk"] = traction.get("level", intelligence.get("traction_risk"))
    damage = tactical.get("trail_damage_risk")
    if isinstance(damage, dict):
        intelligence["trail_damage_risk"] = damage.get(
            "level", intelligence.get("trail_damage_risk")
        )


def _lift_mud_warning(result: dict[str, Any], mud: Mapping[str, Any]) -> None:
    """Expose the mud ground-truth warning on the mission-level warnings list."""
    warnings = result.setdefault("warnings", [])
    source = mud.get("warnings")
    if not isinstance(warnings, list) or not isinstance(source, list):
        return
    if any(isinstance(w, dict) and w.get("code") == "mud_ground_truth_wet_bias" for w in warnings):
        return
    for warning in source:
        if isinstance(warning, dict) and warning.get("code") == "mud_ground_truth_wet_bias":
            warnings.append(dict(warning))
            return


def _result_mud_analysis(result: dict[str, Any]) -> dict[str, Any] | None:
    """Return the successful mud analysis inside a mission result, if any."""
    conditions = result.get("conditions")
    if not isinstance(conditions, dict):
        return None
    mud = conditions.get("mud_risk")
    if not isinstance(mud, dict) or mud.get("status") != "Success":
        return None
    if not isinstance(mud.get("tactical_analysis"), dict):
        return None
    return mud


def _result_mud_soil(result: dict[str, Any]) -> str | None:
    """Extract the analyzed soil type from a mission result."""
    mud = _result_mud_analysis(result)
    if mud is None:
        return None
    tactical = mud.get("tactical_analysis")
    if not isinstance(tactical, dict):
        return None
    soil = str(tactical.get("surface_type") or "").strip().casefold()
    if soil:
        return soil
    context = mud.get("environmental_context")
    if isinstance(context, dict):
        drainage = str(context.get("soil_drainage_class") or "").strip().casefold()
        if drainage:
            return drainage
    return None


def _terrain_entry_for_point(
    knowledge: RiderKnowledge,
    *,
    latitude: float,
    longitude: float,
    soil: str,
    max_distance_km: float = TERRAIN_MATCH_RADIUS_KM,
) -> KnowledgeEntry | None:
    """Return the nearest learned terrain entry for a point and soil type."""
    best_entry: KnowledgeEntry | None = None
    best_distance: float | None = None
    suffix = f"|{soil}"
    for key, centroid in knowledge.terrain_centroids.items():
        if not key.endswith(suffix):
            continue
        entry = knowledge.terrain_entries.get(key, {}).get("mud_ground_truth")
        if entry is None:
            continue
        distance = _haversine_km(latitude, longitude, centroid[0], centroid[1])
        if distance > max_distance_km:
            continue
        if best_distance is None or distance < best_distance:
            best_entry = entry
            best_distance = distance
    return best_entry


def _apply_wet_ground_truth(result: dict[str, Any], entry: KnowledgeEntry) -> bool:
    """Apply one learned wet-bias entry to every analysis present in the result."""
    if entry.value != "wet":
        return False
    changed = False
    mud = _result_mud_analysis(result)
    if mud is not None:
        if apply_ground_truth_bias(mud, wetter=True, rationale=entry.rationale):
            _sync_mud_intelligence(result, mud)
            _lift_mud_warning(result, mud)
            changed = True
    gonogo = result.get("ride_window_planner")
    if isinstance(gonogo, dict):
        changed = (
            apply_gonogo_ground_truth(gonogo, wetter=True, rationale=entry.rationale) or changed
        )
    if "planner_report" in result:
        changed = (
            apply_gonogo_ground_truth(result, wetter=True, rationale=entry.rationale) or changed
        )
    return changed


def apply_terrain_ground_truth(
    result: dict[str, Any],
    knowledge: RiderKnowledge,
    *,
    zone: Any = None,
    latitude: float | None = None,
    longitude: float | None = None,
    soil: str | None = None,
    max_distance_km: float = TERRAIN_MATCH_RADIUS_KM,
) -> bool:
    """Make a result conservative when local ground truth says the terrain is wetter.

    The terrain entry is resolved by the current area hint when the app provides
    one, otherwise by the nearest learned area/soil centroid within
    ``max_distance_km``. Both the TAEL analysis and any Go/No-Go report in the
    result receive the one-category adjustment, and explicit requests still win.
    """
    if not knowledge.enabled or not knowledge.key_enabled("mud_ground_truth"):
        return False

    resolved_zone = zone_key(zone if zone is not None else active_knowledge_zone())
    resolved_soil = (str(soil).strip().casefold() if soil else _result_mud_soil(result)) or None
    entry: KnowledgeEntry | None = None
    if resolved_zone and resolved_soil:
        entry = knowledge.terrain_entries.get(f"{resolved_zone}|{resolved_soil}", {}).get(
            "mud_ground_truth"
        )
    if entry is None and resolved_soil and latitude is not None and longitude is not None:
        entry = _terrain_entry_for_point(
            knowledge,
            latitude=float(latitude),
            longitude=float(longitude),
            soil=resolved_soil,
            max_distance_km=max_distance_km,
        )
    if entry is None:
        return False
    return _apply_wet_ground_truth(result, entry)


def apply_mud_ground_truth(result: dict[str, Any], knowledge: RiderKnowledge, zone: Any) -> bool:
    """Make a mission result conservative when this area/soil is wetter than forecast.

    Kept as the area-based entry point used by the Streamlit app. The TAEL
    adjustment is delegated to ``tools.mud.apply_ground_truth_bias``: effective
    severity thresholds move down one category, mud/traction/damage risk move up
    one bounded step, confidence is capped at ``low``, and any Go/No-Go report in
    the result is re-scored. Coefficients and configured thresholds are
    unchanged, and explicit user requests still win.
    """
    return apply_terrain_ground_truth(result, knowledge, zone=zone)


__all__ = [
    "CLIMB_RATIO_THRESHOLD_M_PER_KM",
    "KNOWLEDGE_DEFAULT_KEYS",
    "KNOWLEDGE_KEYS",
    "KnowledgeEntry",
    "RiderKnowledge",
    "TERRAIN_MATCH_RADIUS_KM",
    "apply_knowledge_defaults",
    "apply_mud_ground_truth",
    "apply_terrain_ground_truth",
    "compute_user_knowledge",
    "format_knowledge_value",
    "resolve_knowledge_user",
    "set_active_knowledge_user",
    "set_active_knowledge_zone",
    "terrain_key",
    "zone_key",
]


__all__ = [
    "CLIMB_RATIO_THRESHOLD_M_PER_KM",
    "KNOWLEDGE_DEFAULT_KEYS",
    "KNOWLEDGE_KEYS",
    "KnowledgeEntry",
    "RiderKnowledge",
    "apply_knowledge_defaults",
    "compute_user_knowledge",
    "format_knowledge_value",
    "terrain_key",
    "zone_key",
]
