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


def test_delete_ride_removes_ride_and_feedback() -> None:
    ride_id = ride_log.save_ride(prompt="Loop", briefing="Done", result=_result())
    ride_log.save_feedback(
        ride_id,
        route_fit="matched",
        conditions="as_forecast",
        fueling="right",
        rating=5,
    )

    assert ride_log.delete_ride(ride_id) is True
    assert ride_log.get_ride(ride_id) is None
    assert ride_log.get_feedback(ride_id) is None
    assert ride_log.delete_ride(ride_id) is False


def test_export_rides_includes_feedback_and_decoded_payload() -> None:
    ride_id = ride_log.save_ride(
        prompt="45 km gravel loop",
        briefing="Mission briefing",
        result=_result(),
        location_name="Girona",
        bike_type="gravel",
    )
    ride_log.save_feedback(
        ride_id,
        route_fit="close",
        conditions="mixed",
        fueling="close",
        rating=4,
    )

    exported = ride_log.export_rides()
    assert exported[0]["id"] == ride_id
    assert exported[0]["location_name"] == "Girona"
    assert exported[0]["warnings"] == ["Mud risk elevated"]
    assert exported[0]["result"]["info"]["distance_km"] == pytest.approx(42.5)
    assert exported[0]["feedback"]["rating"] == 4
    assert "warnings_json" not in exported[0]
    assert "result_json" not in exported[0]


def test_get_ride_export_returns_none_for_missing_ride() -> None:
    assert ride_log.get_ride_export(999_999) is None


def test_feedback_stores_effort_and_distance_fit() -> None:
    ride_id = ride_log.save_ride(prompt="Loop", briefing="Done", result=_result())
    feedback = ride_log.save_feedback(
        ride_id,
        route_fit="close",
        conditions="mixed",
        fueling="wrong",
        effort="too_hard",
        distance_fit="too_long",
        rating=2,
    )

    assert feedback["effort"] == "too_hard"
    assert feedback["distance_fit"] == "too_long"
    stored = ride_log.get_feedback(ride_id)
    assert stored is not None
    assert stored["distance_fit"] == "too_long"

    with pytest.raises(ValueError, match="effort"):
        ride_log.save_feedback(
            ride_id,
            route_fit="close",
            conditions="mixed",
            fueling="wrong",
            effort="exhausting",
            rating=2,
        )


def test_feedback_stores_battery_fit_and_rejects_unknown_values() -> None:
    ride_id = ride_log.save_ride(prompt="Loop", briefing="Done", result=_result())
    feedback = ride_log.save_feedback(
        ride_id,
        route_fit="close",
        conditions="mixed",
        fueling="right",
        battery_fit="more",
        rating=4,
    )

    assert feedback["battery_fit"] == "more"
    stored = ride_log.get_feedback(ride_id)
    assert stored is not None
    assert stored["battery_fit"] == "more"

    with pytest.raises(ValueError, match="battery"):
        ride_log.save_feedback(
            ride_id,
            route_fit="close",
            conditions="mixed",
            fueling="right",
            battery_fit="flat",
            rating=4,
        )


def test_feedback_stores_mud_actual_and_rejects_unknown_values() -> None:
    ride_id = ride_log.save_ride(prompt="Loop", briefing="Done", result=_result())
    feedback = ride_log.save_feedback(
        ride_id,
        route_fit="close",
        conditions="mixed",
        fueling="right",
        mud_actual="very_muddy",
        rating=2,
    )

    assert feedback["mud_actual"] == "very_muddy"
    stored = ride_log.get_feedback(ride_id)
    assert stored is not None
    assert stored["mud_actual"] == "very_muddy"

    with pytest.raises(ValueError, match="mud actual"):
        ride_log.save_feedback(
            ride_id,
            route_fit="close",
            conditions="mixed",
            fueling="right",
            mud_actual="swamp",
            rating=2,
        )


def test_rides_are_scoped_by_user() -> None:
    first = ride_log.save_ride(user_id=1, prompt="First", briefing="Done", result=_result())
    second = ride_log.save_ride(user_id=2, prompt="Second", briefing="Done", result=_result())

    assert [ride["id"] for ride in ride_log.list_rides(user_id=1)] == [first]
    assert [ride["id"] for ride in ride_log.list_rides(user_id=2)] == [second]
    assert ride_log.get_ride(second, user_id=1) is None
    assert ride_log.get_ride(second, user_id=2) is not None
    assert ride_log.export_rides(user_id=1)[0]["id"] == first
    assert ride_log.get_ride_export(second, user_id=1) is None


def test_feedback_cannot_cross_users() -> None:
    ride_id = ride_log.save_ride(user_id=1, prompt="First", briefing="Done", result=_result())

    with pytest.raises(ValueError, match="belong"):
        ride_log.save_feedback(
            ride_id,
            user_id=2,
            route_fit="matched",
            conditions="as_forecast",
            fueling="right",
            rating=5,
        )
    assert ride_log.get_feedback(ride_id, user_id=2) is None


def test_purge_unowned_rides_keeps_owned_history() -> None:
    legacy = ride_log.save_ride(prompt="Legacy", briefing="Done", result=_result())
    owned = ride_log.save_ride(user_id=1, prompt="Owned", briefing="Done", result=_result())

    assert ride_log.purge_unowned_rides() == 1
    assert ride_log.get_ride(legacy) is None
    assert ride_log.get_ride(owned, user_id=1) is not None


def test_delete_ride_requires_owner() -> None:
    ride_id = ride_log.save_ride(user_id=1, prompt="First", briefing="Done", result=_result())

    assert ride_log.delete_ride(ride_id, user_id=2) is False
    assert ride_log.get_ride(ride_id, user_id=1) is not None
    assert ride_log.delete_ride(ride_id, user_id=1) is True
    assert ride_log.get_ride(ride_id) is None
