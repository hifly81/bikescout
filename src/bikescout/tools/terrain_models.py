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

"""Version identifiers and shared primitives for terrain heuristics.

BikeScout intentionally exposes different category and performance models at
different entry points. The identifiers in this module make that divergence
explicit in response metadata so consumers never mistake a heuristic for an
official or interchangeable metric.
"""

from __future__ import annotations

TERRAIN_ALGORITHM_ID = "bikescout.terrain.fiets.v1"
SCOUT_DIFFICULTY_ID = "bikescout.scout.difficulty.v1"
SCOUT_PERFORMANCE_ID = "bikescout.scout.vam.v1"
RACE_ALGORITHM_ID = "bikescout.race.climb.v1"
RACE_PERFORMANCE_ID = "bikescout.race.power.v1"

DIVERGENCE_NOTE = (
    "Terrain uses a noise-filtered FIETS model, scouting uses a distance/ascent "
    "difficulty label with VAM timing, and race analysis uses a separate GPX "
    "heuristic with power-balance timing. The models are intentionally distinct "
    "and are not interchangeable."
)


def fiets_index(gain_m: float, length_m: float, summit_elevation_m: float) -> float:
    """Compute the FIETS difficulty index used by the terrain engine."""
    if length_m <= 0:
        return 0.0
    altitude_bonus = max(0.0, (summit_elevation_m - 1000.0) / 1000.0)
    return gain_m**2 / (length_m * 10.0) + altitude_bonus


def race_climb_score(gain_m: float, avg_grade: float) -> float:
    """Compute the coarse race climb score; not an official UCI calculation."""
    return gain_m * avg_grade / 10.0


def vam_m_per_h(gain_m: float, hours: float) -> int:
    """Compute vertical ascent meters per hour, guarding against zero duration."""
    if hours <= 0:
        return 0
    return int(gain_m / hours)
