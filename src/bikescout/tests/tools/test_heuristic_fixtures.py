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

"""Representative MTB/gravel/road/e-bike fixtures for heuristic regressions."""

from __future__ import annotations

import pytest

from bikescout.schemas import BikeSetup, MissionConstraints, RiderProfile
from bikescout.tools.battery import BatteryService
from bikescout.tools.bike_setup import BikeSetupService, PRESSURE_BOUNDS_PSI
from bikescout.tools.race.analysis import _detect_uci_climbs, _process_segments
from bikescout.tools.scouting import calculate_performance_metrics
from bikescout.tools.terrain import analyze_terrain_profile
from bikescout.tools.terrain_models import RACE_ALGORITHM_ID, TERRAIN_ALGORITHM_ID


def _geometry() -> list[list[float]]:
    """A synthetic 40-sample rolling route with one sustained climb."""
    points: list[list[float]] = []
    for index in range(40):
        elevation = 100.0 + (index * 4.0 if index <= 20 else (40 - index) * 4.0)
        points.append([10.0 + index * 0.001, 45.0, elevation])
    return points


@pytest.mark.parametrize(
    ("bike_type", "tire_size", "tire_width_mm", "profile", "surface_type"),
    [
        ("mtb", "29", 54, "cycling-mountain", "Dirt"),
        ("gravel", "700c", 40, "cycling-road", "Gravel"),
        ("road", "700c", 32, "cycling-road", "Asphalt"),
        ("e-mtb", "29", 60, "cycling-electric", "Dirt"),
    ],
)
def test_representative_ride_fixture(
    bike_type: str,
    tire_size: str,
    tire_width_mm: int,
    profile: str,
    surface_type: str,
) -> None:
    rider = RiderProfile(
        weight_kg=82.0,
        gender="male",
        fitness_level="intermediate",
        sweat_profile="standard",
    )
    bike = BikeSetup(
        bike_type=bike_type,  # type: ignore[arg-type]
        tire_size=tire_size,  # type: ignore[arg-type]
        tire_width_mm=tire_width_mm,
        is_ebike=bike_type == "e-mtb",
    )
    mission = MissionConstraints(profile=profile, total_length_km=30)  # type: ignore[arg-type]
    assert mission.total_length_km == 30
    geometry = _geometry()

    terrain = analyze_terrain_profile(geometry, bike_type=bike.bike_type, extras={})
    assert terrain["profile_points"] >= 5
    assert terrain["total_ascent_m"] > 0

    performance = calculate_performance_metrics(12.0, terrain["total_ascent_m"], rider, bike)
    assert performance["estimated_hours"] > 0
    assert performance["applied_base_speed"] > 0

    tire = BikeSetupService().get_tire_setup(
        bike_type=bike.bike_type,
        tire_size_option=bike.tire_size,
        mud_index=0.2,
        surface_type=surface_type,
        rider_weight_kg=rider.weight_kg,
        tire_width_mm=bike.tire_width_mm,
        technical_difficulty=terrain.get("technical_difficulty"),
        ascent_m=terrain["total_ascent_m"],
    )
    low, high = PRESSURE_BOUNDS_PSI[bike_type]
    assert low <= tire.psi_front <= high
    assert low <= tire.psi_rear <= high
    assert tire.pressure_bounds_psi == {"min_psi": low, "max_psi": high}
    assert tire.confidence == "low"
    assert tire.calibration_note

    if bike.is_ebike:
        segments = [
            (climb["length_m"], climb["gain_m"])
            for climb in terrain["climbs"]
            if climb["length_m"] > 0
        ]
        battery = BatteryService().calculate_battery_drain(
            battery_wh=bike.battery_wh,
            assist_level="Trail",
            weight_kg=rider.weight_kg + 24,
            ascent_m=terrain["total_ascent_m"],
            distance_km=12.0,
            surface_breakdown={surface_type: 100},
            mud_index=0.2,
            grade_segments_m=segments or None,
        )
        assert battery["status"] == "Success"
        assert battery["assumptions"]["confidence"] == "low"
        assert battery["assumptions"]["grade_model"] in {"segment_aware", "average_grade"}


def test_scout_and_race_fixtures_keep_versioned_divergence() -> None:
    geometry = _geometry()
    terrain = analyze_terrain_profile(geometry, bike_type="road", extras={})
    points = [{"lat": row[1], "lon": row[0], "ele": row[2], "time": None} for row in geometry]
    race_climbs = _detect_uci_climbs(_process_segments(points, "road"))

    assert terrain["climbs"] or race_climbs
    assert terrain["data_confidence_basis"]
    assert all(climb["category_system"] == RACE_ALGORITHM_ID for climb in race_climbs)
    if terrain["climbs"]:
        assert all(climb["fiets_index"] >= 0 for climb in terrain["climbs"])
    # The same geometry goes through distinct, clearly named models.
    assert TERRAIN_ALGORITHM_ID != RACE_ALGORITHM_ID
