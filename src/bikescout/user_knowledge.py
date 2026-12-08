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
import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from bikescout.auth import get_user
from bikescout.local_db import connect
from bikescout.ride_log import (
    BATTERY_FIT_FACTORS,
    CONDITION_OPTIONS,
    DISTANCE_FIT_OPTIONS,
    EFFORT_OPTIONS,
)

MIN_CALIBRATION_SAMPLES = 2
MIN_FITNESS_SAMPLES = 3
MIN_CONTEXT_SAMPLES = 2
MIN_ZONE_SAMPLES = 3
MAX_FEEDBACK_ROWS = 40
SWEAT_RATE_STEP_ML = 50.0
CLIMB_RATIO_THRESHOLD_M_PER_KM = 20.0

KNOWLEDGE_KEYS = (
    "complexity",
    "distance_flex_percent",
    "fitness_level",
    "climb_sensitivity",
    "sweat_rate_ml_per_hour",
    "mud_sensitivity",
    "battery_drain_factor",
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
    the ride area. Context-specific values win over account-wide ones, and the
    account-wide value remains the fallback when a context has too few samples.
    """

    enabled: bool
    sample_size: int
    entries: Mapping[str, KnowledgeEntry]
    bike_entries: Mapping[str, Mapping[str, KnowledgeEntry]] = field(default_factory=dict)
    zone_entries: Mapping[str, Mapping[str, KnowledgeEntry]] = field(default_factory=dict)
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
        if not self.has_signal(bike_type=bike_type, zone=zone):
            return None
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
        if not value_lines:
            return None
        lines.extend(value_lines)
        return "\n".join(lines)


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
                f.created_at AS feedback_at, f.route_fit, f.conditions,
                f.fueling, f.effort, f.distance_fit, f.battery_fit, f.rating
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
                "feedback_at": feedback_at,
                "route_fit": row["route_fit"],
                "conditions": row["conditions"],
                "fueling": row["fueling"],
                "effort": row["effort"],
                "distance_fit": row["distance_fit"],
                "battery_fit": row["battery_fit"],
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

    return RiderKnowledge(
        enabled=enabled,
        sample_size=len(rows),
        entries=entries,
        bike_entries=bike_entries,
        zone_entries=zone_entries,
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


__all__ = [
    "CLIMB_RATIO_THRESHOLD_M_PER_KM",
    "KNOWLEDGE_DEFAULT_KEYS",
    "KNOWLEDGE_KEYS",
    "KnowledgeEntry",
    "RiderKnowledge",
    "apply_knowledge_defaults",
    "compute_user_knowledge",
    "format_knowledge_value",
    "zone_key",
]
