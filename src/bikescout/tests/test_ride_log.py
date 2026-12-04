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

from __future__ import annotations

from pathlib import Path

import pytest

from bikescout import ride_log


def _result(**info_overrides):
    info = {
        "route_type": "Round Trip",
        "distance_km": 42.5,
        "ascent_m": 780,
        "difficulty": "Moderate",
    }
    info.update(info_overrides)
    return {"status": "Success", "info": info, "warnings": ["Mud risk elevated"]}


def test_database_path_honours_environment_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "custom.sqlite"
    monkeypatch.setenv(ride_log.DB_PATH_ENV, str(target))
    assert ride_log.database_path() == target


def test_save_and_read_ride_round_trip() -> None:
    ride_id = ride_log.save_ride(
        prompt="45 km gravel loop",
        briefing="Mission briefing",
        result=_result(),
        raw_args={"bike_type": "gravel"},
        effective_args={"bike_type": "gravel", "total_length_km": 45},
        trace_id="trace-1",
        session_id="session-1",
        model="Qwen",
        location_name="Girona",
        target_date="2026-12-03",
        bike_type="gravel",
        route_mode="loop",
        verdict="GO",
    )

    ride = ride_log.get_ride(ride_id)
    assert ride is not None
    assert ride["location_name"] == "Girona"
    assert ride["distance_km"] == pytest.approx(42.5)
    assert ride["ascent_m"] == pytest.approx(780)
    assert ride["verdict"] == "GO"
    assert ride["warnings"] == ["Mud risk elevated"]
    assert ride["raw_args"] == {"bike_type": "gravel"}
    assert ride["result"]["info"]["distance_km"] == pytest.approx(42.5)

    summaries = ride_log.list_rides()
    assert summaries[0]["id"] == ride_id
    assert summaries[0]["trace_id"] == "trace-1"
    assert summaries[0]["user_rating"] is None


def test_save_ride_tolerates_missing_info() -> None:
    ride_id = ride_log.save_ride(prompt="No route", briefing="Failed", result={"status": "Error"})
    ride = ride_log.get_ride(ride_id)
    assert ride is not None
    assert ride["distance_km"] is None
    assert ride["result"] == {"status": "Error"}


@pytest.mark.parametrize(
    ("route_fit", "expected"),
    [("matched", 1.0), ("close", 0.5), ("missed", 0.0)],
)
def test_feedback_maps_route_fit_to_verdict_accuracy(route_fit: str, expected: float) -> None:
    ride_id = ride_log.save_ride(prompt="Loop", briefing="Done", result=_result())
    feedback = ride_log.save_feedback(
        ride_id,
        route_fit=route_fit,
        conditions="mixed",
        fueling="close",
        rating=4,
        note="  windier than forecast  ",
    )

    assert feedback["verdict_accuracy"] == pytest.approx(expected)
    assert feedback["rating"] == 4
    assert feedback["note"] == "  windier than forecast  "
    assert feedback["scores_synced"] == 0

    stored = ride_log.get_feedback(ride_id)
    assert stored is not None
    assert stored["route_fit"] == route_fit


def test_feedback_is_upserted_and_resets_sync_flag() -> None:
    ride_id = ride_log.save_ride(prompt="Loop", briefing="Done", result=_result())
    ride_log.save_feedback(
        ride_id,
        route_fit="matched",
        conditions="as_forecast",
        fueling="right",
        rating=5,
    )
    ride_log.mark_scores_synced(ride_id, True)
    synced = ride_log.get_feedback(ride_id)
    assert synced is not None
    assert synced["scores_synced"] == 1

    ride_log.save_feedback(
        ride_id,
        route_fit="missed",
        conditions="off",
        fueling="wrong",
        rating=2,
    )
    updated = ride_log.get_feedback(ride_id)
    assert updated is not None
    assert updated["verdict_accuracy"] == pytest.approx(0.0)
    assert updated["rating"] == 2
    assert updated["scores_synced"] == 0


def test_feedback_rejects_unknown_values() -> None:
    ride_id = ride_log.save_ride(prompt="Loop", briefing="Done", result=_result())
    with pytest.raises(ValueError):
        ride_log.save_feedback(
            ride_id,
            route_fit="unknown",
            conditions="mixed",
            fueling="close",
            rating=3,
        )
    with pytest.raises(ValueError):
        ride_log.save_feedback(
            ride_id,
            route_fit="matched",
            conditions="mixed",
            fueling="close",
            rating=6,
        )
