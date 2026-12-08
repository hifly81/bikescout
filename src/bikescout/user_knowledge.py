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
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping

from bikescout.auth import get_user
from bikescout.local_db import connect
from bikescout.ride_log import (
    CONDITION_OPTIONS,
    DISTANCE_FIT_OPTIONS,
    EFFORT_OPTIONS,
)

MIN_CALIBRATION_SAMPLES = 2
MIN_FITNESS_SAMPLES = 3
MAX_FEEDBACK_ROWS = 40
SWEAT_RATE_STEP_ML = 50.0

KNOWLEDGE_KEYS = (
    "complexity",
    "distance_flex_percent",
    "fitness_level",
    "sweat_rate_ml_per_hour",
    "mud_sensitivity",
)

EFFORT_COMPLEXITY_DELTA = {"too_easy": 1, "right": 0, "too_hard": -1}
DISTANCE_EFFORT_SIGNAL = {"too_short": 1, "right": 0, "too_long": -1}
MUD_SENSITIVITY_LABELS = {
    "high": "expect worse-than-forecast terrain: plan conservatively",
    "normal": "forecast accuracy is mixed: keep the current caution",
    "low": "forecasts have held up: standard mud caution is enough",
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
    """Explainable calibration for one local account."""

    enabled: bool
    sample_size: int
    entries: Mapping[str, KnowledgeEntry]

    def value(self, key: str) -> Any:
        entry = self.entries.get(key)
        return entry.value if entry is not None else None

    def active_value(self, key: str) -> Any:
        """Return a value only while calibration is enabled."""
        return self.value(key) if self.enabled else None

    def has_signal(self) -> bool:
        return self.enabled and bool(self.entries)

    def as_prompt_block(self) -> str | None:
        """Render a compact prompt block, or ``None`` when nothing is learned."""
        if not self.has_signal():
            return None
        lines = [
            "Learned rider defaults from past rides. Use them only as defaults;",
            "any explicit request in the conversation overrides them.",
        ]
        for key in KNOWLEDGE_KEYS:
            entry = self.entries.get(key)
            if entry is None:
                continue
            lines.append(
                f"- {entry.label}: {format_knowledge_value(key, entry.value)} ({entry.rationale})"
            )
        return "\n".join(lines)


def format_knowledge_value(key: str, value: Any) -> str:
    if key == "distance_flex_percent":
        return f"{int(value)}%"
    if key == "complexity":
        return f"{int(value)}/5"
    if key == "sweat_rate_ml_per_hour":
        return f"{int(round(float(value)))} ml/h"
    if key == "mud_sensitivity":
        return str(value)
    return str(value)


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
    for field in ("raw_args", "effective_args"):
        args = row.get(field)
        if isinstance(args, Mapping):
            candidate = args.get("complexity")
            if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
                return int(_clamp(float(candidate), 1, 5))
    return _complexity_from_difficulty(row.get("difficulty"))


def _ride_sweat_rate(row: Mapping[str, Any]) -> float | None:
    for field in ("raw_args", "effective_args"):
        args = row.get(field)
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
                r.raw_args_json, r.effective_args_json,
                f.created_at AS feedback_at, f.route_fit, f.conditions,
                f.fueling, f.effort, f.distance_fit, f.rating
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
                "raw_args": _json_load(row["raw_args_json"]),
                "effective_args": _json_load(row["effective_args_json"]),
                "feedback_at": feedback_at,
                "route_fit": row["route_fit"],
                "conditions": row["conditions"],
                "fueling": row["fueling"],
                "effort": row["effort"],
                "distance_fit": row["distance_fit"],
                "rating": row["rating"],
            }
        )
    return result


def _complexity_entry(rows: list[dict[str, Any]]) -> KnowledgeEntry | None:
    targets: list[int] = []
    for row in rows:
        base = _ride_complexity(row)
        if base is None:
            continue
        effort = str(row.get("effort") or "")
        delta = EFFORT_COMPLEXITY_DELTA.get(effort, 0)
        targets.append(_round_half_up(_clamp(base + delta, 1, 5)))
    if len(targets) < MIN_CALIBRATION_SAMPLES:
        return None
    value = _round_half_up(_clamp(sum(targets) / len(targets), 1, 5))
    return KnowledgeEntry(
        label="Preferred difficulty",
        value=value,
        rationale=(
            f"planned difficulty plus effort feedback on {len(targets)} rides "
            f"averages {sum(targets) / len(targets):.2f}/5"
        ),
        sample_size=len(targets),
    )


def _distance_flex_entry(rows: list[dict[str, Any]]) -> KnowledgeEntry | None:
    fits = [
        str(row["distance_fit"]) for row in rows if row.get("distance_fit") in DISTANCE_FIT_OPTIONS
    ]
    if len(fits) < MIN_CALIBRATION_SAMPLES:
        return None
    matched = fits.count("right")
    value = _round_half_up(_clamp((1 - matched / len(fits)) * 20, 0, 20))
    return KnowledgeEntry(
        label="Distance tolerance",
        value=value,
        rationale=(
            f"{matched} of {len(fits)} recent rides matched the planned distance; "
            f"tolerance set to {value}%"
        ),
        sample_size=len(fits),
    )


def _fitness_entry(rows: list[dict[str, Any]]) -> KnowledgeEntry | None:
    signals: list[int] = []
    for row in rows:
        effort = str(row.get("effort") or "")
        if effort in EFFORT_OPTIONS:
            signals.append(EFFORT_COMPLEXITY_DELTA.get(effort, 0))
        distance_fit = str(row.get("distance_fit") or "")
        if distance_fit in DISTANCE_FIT_OPTIONS:
            signals.append(DISTANCE_EFFORT_SIGNAL.get(distance_fit, 0))
    if len(signals) < MIN_FITNESS_SAMPLES:
        return None
    score = sum(signals) / len(signals)
    if score >= 0.5:
        value = "pro"
    elif score <= -0.5:
        value = "beginner"
    else:
        value = "intermediate"
    return KnowledgeEntry(
        label="Fitness level",
        value=value,
        rationale=(
            f"effort and distance feedback on {len(signals)} signals averages "
            f"{score:+.2f}; level set to {value}"
        ),
        sample_size=len(signals),
    )


def _sweat_rate_entry(rows: list[dict[str, Any]]) -> KnowledgeEntry | None:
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
    if len(rates) < MIN_CALIBRATION_SAMPLES:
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


def _mud_entry(rows: list[dict[str, Any]]) -> KnowledgeEntry | None:
    conditions = [
        str(row["conditions"])
        for row in rows
        if str(row.get("bike_type") or "") in {"mtb", "gravel", "e-mtb", "enduro"}
        and row.get("conditions") in CONDITION_OPTIONS
    ]
    if len(conditions) < MIN_CALIBRATION_SAMPLES:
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


def compute_user_knowledge(user_id: int) -> RiderKnowledge:
    """Aggregate one account's feedback into explainable planner defaults."""
    user = get_user(user_id)
    if user is None:
        return RiderKnowledge(enabled=False, sample_size=0, entries={})

    enabled = bool(user.get("knowledge_enabled", True))
    reset_at = user.get("knowledge_reset_at")
    rows = _load_feedback_rows(user_id, str(reset_at) if reset_at else None)

    entries: dict[str, KnowledgeEntry] = {}
    for key, entry in (
        ("complexity", _complexity_entry(rows)),
        ("distance_flex_percent", _distance_flex_entry(rows)),
        ("fitness_level", _fitness_entry(rows)),
        ("sweat_rate_ml_per_hour", _sweat_rate_entry(rows)),
        ("mud_sensitivity", _mud_entry(rows)),
    ):
        if entry is not None:
            entries[key] = entry

    return RiderKnowledge(enabled=enabled, sample_size=len(rows), entries=entries)


def apply_knowledge_defaults(
    args: Mapping[str, Any],
    knowledge: RiderKnowledge,
    *,
    protected: tuple[str, ...] = (),
) -> tuple[dict[str, Any], list[str]]:
    """Fill only absent planner arguments, never overriding explicit values."""
    merged = dict(args)
    applied: list[str] = []
    if not knowledge.has_signal():
        return merged, applied
    for key in KNOWLEDGE_KEYS:
        entry = knowledge.entries.get(key)
        if entry is None or key in merged or key in protected:
            continue
        merged[key] = entry.value
        applied.append(key)
    return merged, applied


__all__ = [
    "KNOWLEDGE_KEYS",
    "KnowledgeEntry",
    "RiderKnowledge",
    "apply_knowledge_defaults",
    "compute_user_knowledge",
    "format_knowledge_value",
]
