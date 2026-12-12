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

from typing import Any

import pytest

from bikescout import auth, ride_log, user_knowledge


def _ride(
    user_id: int,
    *,
    difficulty: str | None = None,
    bike_type: str = "mtb",
    ascent_m: float | None = None,
    location_name: str | None = None,
    raw_args: dict[str, Any] | None = None,
) -> int:
    info: dict[str, Any] = {"distance_km": 30.0}
    if difficulty is not None:
        info["difficulty"] = difficulty
    if ascent_m is not None:
        info["ascent_m"] = ascent_m
    return ride_log.save_ride(
        user_id=user_id,
        prompt="Test ride",
        briefing="Briefing",
        result={"status": "Success", "info": info},
        bike_type=bike_type,
        location_name=location_name,
        raw_args=raw_args,
    )


def _feedback(
    ride_id: int,
    *,
    user_id: int,
    effort: str | None = None,
    distance_fit: str | None = None,
    conditions: str | None = None,
    fueling: str | None = None,
    battery_fit: str | None = None,
    mud_actual: str | None = None,
) -> None:
    ride_log.save_feedback(
        ride_id,
        user_id=user_id,
        route_fit="matched",
        conditions=conditions or "as_forecast",
        fueling=fueling or "right",
        effort=effort,
        distance_fit=distance_fit,
        battery_fit=battery_fit,
        mud_actual=mud_actual,
        rating=4,
    )


def test_new_account_has_no_learned_values() -> None:
    user = auth.create_user("rider", "password123")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.enabled is True
    assert knowledge.entries == {}
    assert knowledge.as_prompt_block() is None


def test_complexity_learns_from_effort_feedback() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"], difficulty="Hard")
        _feedback(ride_id, user_id=user["id"], effort="too_hard")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.value("complexity") == 3
    assert knowledge.entries["complexity"].sample_size == 2


def test_hilly_too_hard_feedback_weights_difficulty_down() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"], difficulty="Hard", ascent_m=900)
        _feedback(ride_id, user_id=user["id"], effort="too_hard")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.value("complexity") == 2
    assert "hilly ride" in knowledge.entries["complexity"].rationale


def test_climb_sensitivity_learns_from_hilly_feedback() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"], ascent_m=900)
        _feedback(ride_id, user_id=user["id"], effort="too_hard")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.value("climb_sensitivity") == "high"
    assert knowledge.entries["climb_sensitivity"].sample_size == 2


def test_climb_sensitivity_is_low_when_hilly_rides_go_well() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"], ascent_m=900)
        _feedback(ride_id, user_id=user["id"], effort="right")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.value("climb_sensitivity") == "low"


def test_hilly_distance_misses_raise_tolerance() -> None:
    user = auth.create_user("rider", "password123")
    for fit in ("right", "too_long", "too_long"):
        ride_id = _ride(user["id"], ascent_m=750)
        _feedback(ride_id, user_id=user["id"], distance_fit=fit)

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.value("distance_flex_percent") == 18
    assert "hilly ride" in knowledge.entries["distance_flex_percent"].rationale


def test_bike_specific_knowledge_overrides_the_account_wide_value() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"], difficulty="Hard", bike_type="gravel")
        _feedback(ride_id, user_id=user["id"], effort="too_hard")
    for _ in range(2):
        ride_id = _ride(user["id"], difficulty="Hard", bike_type="mtb")
        _feedback(ride_id, user_id=user["id"], effort="right")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.value("complexity") == 4
    assert knowledge.active_value("complexity", bike_type="gravel") == 3
    assert knowledge.active_value("complexity", bike_type="mtb") == 4
    assert knowledge.active_value("complexity", bike_type="road") == 4


def test_zone_specific_knowledge_needs_three_rides() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(3):
        ride_id = _ride(user["id"], location_name="Colli Euganei, Italy")
        _feedback(ride_id, user_id=user["id"], distance_fit="right")
    for _ in range(2):
        ride_id = _ride(user["id"], location_name="Trento, Italy")
        _feedback(ride_id, user_id=user["id"], distance_fit="too_long")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.value("distance_flex_percent") == 8
    assert user_knowledge.zone_key("Colli Euganei, Italy") == "colli euganei"
    assert knowledge.zone_entries["colli euganei"]["distance_flex_percent"].value == 0
    assert "trento" not in knowledge.zone_entries
    assert knowledge.active_value("distance_flex_percent", zone="Colli Euganei, Italy") == 0


def test_distance_tolerance_learns_from_distance_fit() -> None:
    user = auth.create_user("rider", "password123")
    for fit in ("right", "too_long", "too_long"):
        ride_id = _ride(user["id"])
        _feedback(ride_id, user_id=user["id"], distance_fit=fit)

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.value("distance_flex_percent") == 13


def test_fitness_level_learns_from_effort_and_distance_signals() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"])
        _feedback(ride_id, user_id=user["id"], effort="too_easy", distance_fit="too_short")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.value("fitness_level") == "pro"


def test_sweat_rate_uses_median_and_fueling_adjustment() -> None:
    user = auth.create_user("rider", "password123")
    for rate in (900.0, 1000.0):
        ride_id = _ride(user["id"], raw_args={"sweat_rate_ml_per_hour": rate})
        _feedback(ride_id, user_id=user["id"], fueling="wrong")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.value("sweat_rate_ml_per_hour") == 1050


def test_mud_sensitivity_learns_from_off_road_conditions() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"], bike_type="mtb")
        _feedback(ride_id, user_id=user["id"], conditions="off")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.value("mud_sensitivity") == "high"


def test_mud_sensitivity_ignores_road_rides() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"], bike_type="road")
        _feedback(ride_id, user_id=user["id"], conditions="off")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert "mud_sensitivity" not in knowledge.entries


def test_battery_use_learns_from_e_bike_feedback() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"], bike_type="e-mtb")
        _feedback(ride_id, user_id=user["id"], battery_fit="more")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.value("battery_drain_factor") == 1.2
    assert knowledge.entries["battery_drain_factor"].sample_size == 2
    assert "above the plan" in knowledge.entries["battery_drain_factor"].rationale


def test_battery_use_ignores_non_e_bike_rides() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"], bike_type="mtb")
        _feedback(ride_id, user_id=user["id"], battery_fit="more")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert "battery_drain_factor" not in knowledge.entries


def test_battery_knowledge_only_appears_in_e_bike_prompts() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"], bike_type="e-mtb")
        _feedback(ride_id, user_id=user["id"], battery_fit="more")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    mtb_block = knowledge.as_prompt_block(bike_type="mtb")
    assert mtb_block is not None
    assert "Battery use vs estimate" not in mtb_block

    ebike_block = knowledge.as_prompt_block(bike_type="e-mtb")
    assert ebike_block is not None
    assert "Battery use vs estimate" in ebike_block
    assert "+20% vs plan" in ebike_block


def _mud_ride(
    user_id: int,
    *,
    soil: str = "clay",
    score: str = "Low",
    latitude: float | None = None,
    longitude: float | None = None,
) -> int:
    raw_args: dict[str, Any] = {}
    if latitude is not None and longitude is not None:
        raw_args = {"latitude": latitude, "longitude": longitude}
    return ride_log.save_ride(
        user_id=user_id,
        prompt="Mud ride",
        briefing="Briefing",
        result={
            "status": "Success",
            "info": {"distance_km": 30.0, "difficulty": "Moderate", "ascent_m": 300},
            "conditions": {
                "mud_risk": {
                    "status": "Success",
                    "metadata": {"model_confidence": "low", "model_confidence_reason": "base"},
                    "tactical_analysis": {"mud_risk_score": score, "surface_type": soil},
                    "environmental_context": {"soil_drainage_class": soil},
                }
            },
        },
        bike_type="mtb",
        location_name="Finale Ligure, Italy",
        raw_args=raw_args,
    )


def test_mud_ground_truth_learns_wetter_area_soil_bias() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _mud_ride(user["id"], soil="clay", score="Low")
        _feedback(ride_id, user_id=user["id"], mud_actual="very_muddy")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert "mud_ground_truth" in knowledge.terrain_entries["finale ligure|clay"]
    entry = knowledge.terrain_entries["finale ligure|clay"]["mud_ground_truth"]
    assert entry.value == "wet"
    block = knowledge.as_prompt_block(bike_type="mtb", zone="Finale Ligure, Italy")
    assert block is not None
    assert "Mud ground truth" in block
    assert "finale ligure / clay" in block


def test_mud_ground_truth_not_shown_for_road_prompt() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _mud_ride(user["id"], soil="clay", score="Low")
        _feedback(ride_id, user_id=user["id"], mud_actual="very_muddy")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    block = knowledge.as_prompt_block(bike_type="road", zone="Finale Ligure, Italy")
    assert block is None or "Mud ground truth" not in block


def test_apply_mud_ground_truth_escalates_severity_and_lowers_confidence() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _mud_ride(user["id"], soil="clay", score="Low")
        _feedback(ride_id, user_id=user["id"], mud_actual="very_muddy")
    knowledge = user_knowledge.compute_user_knowledge(user["id"])
    result = {
        "conditions": {
            "mud_risk": {
                "status": "Success",
                "metadata": {"model_confidence": "low-medium", "model_confidence_reason": "base"},
                "tactical_analysis": {
                    "mud_risk_score": "Low",
                    "surface_type": "clay",
                    "traction_risk": {"level": "Low", "advice": "hardpack"},
                    "trail_damage_risk": {"level": "Low", "advice": "solid"},
                },
            }
        },
        "info": {
            "surface_analysis": {
                "tactical_briefing": {
                    "mud_intelligence": {
                        "label": "Low",
                        "traction_risk": "Low",
                        "trail_damage_risk": "Low",
                    }
                }
            }
        },
        "ride_window_planner": {
            "status": "Success",
            "metadata": {"mud_model_confidence": "low-medium"},
            "planner_report": {
                "verdict": "GO",
                "tactical_color": "GREEN",
                "confidence_score": "76.0/100",
                "environmental_briefing": {"message": "Caution: mud index is 2.00 mm"},
                "mud_risk_impact": "2.00mm",
            },
        },
        "warnings": [],
    }

    changed = user_knowledge.apply_mud_ground_truth(result, knowledge, "Finale Ligure, Italy")

    assert changed is True
    mud = result["conditions"]["mud_risk"]
    tactical = mud["tactical_analysis"]
    assert tactical["mud_risk_score"] == "Medium"
    assert tactical["mud_risk_score_baseline"] == "Low"
    assert tactical["traction_risk"]["level"] == "Medium"
    assert tactical["trail_damage_risk"]["level"] == "Medium"
    assert mud["metadata"]["model_confidence"] == "low"
    assert "shifted one category lower" in mud["metadata"]["model_confidence_reason"]
    assert mud["metadata"]["ground_truth_bias"] == "wetter_than_forecast"
    assert mud["metadata"]["ground_truth_threshold_shift"] == "one_category_lower"
    assert any(w["code"] == "mud_ground_truth_wet_bias" for w in result["warnings"])
    intelligence = result["info"]["surface_analysis"]["tactical_briefing"]["mud_intelligence"]
    assert intelligence == {
        "label": "Medium",
        "traction_risk": "Medium",
        "trail_damage_risk": "Medium",
    }
    gonogo = result["ride_window_planner"]
    assert gonogo["planner_report"]["verdict"] == "CAUTION"
    assert gonogo["planner_report"]["mud_risk_impact"] == "4.00mm"
    assert gonogo["metadata"]["ground_truth_bias"] == "wetter_than_forecast"


def test_apply_mud_ground_truth_ignores_when_not_wet_bias() -> None:
    entry = user_knowledge.KnowledgeEntry(
        label="Mud ground truth", value="dry", rationale="ok", sample_size=2
    )
    knowledge = user_knowledge.RiderKnowledge(
        enabled=True,
        sample_size=2,
        entries={},
        terrain_entries={"finale ligure|clay": {"mud_ground_truth": entry}},
    )
    result = {
        "conditions": {
            "mud_risk": {
                "status": "Success",
                "metadata": {"model_confidence": "low-medium"},
                "tactical_analysis": {"surface_type": "clay"},
            }
        },
        "warnings": [],
    }

    changed = user_knowledge.apply_mud_ground_truth(result, knowledge, "Finale Ligure, Italy")

    assert changed is False
    assert result["conditions"]["mud_risk"]["metadata"]["model_confidence"] == "low-medium"
    assert result["warnings"] == []


def test_knowledge_is_scoped_to_the_owner() -> None:
    first = auth.create_user("first", "password123")
    second = auth.create_user("second", "password123")
    for _ in range(2):
        ride_id = _ride(first["id"], difficulty="Hard")
        _feedback(ride_id, user_id=first["id"], effort="too_hard")

    assert user_knowledge.compute_user_knowledge(first["id"]).value("complexity") == 3
    assert user_knowledge.compute_user_knowledge(second["id"]).entries == {}


def test_reset_ignores_feedback_saved_before_the_reset() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"], difficulty="Hard")
        _feedback(ride_id, user_id=user["id"], effort="too_hard")

    assert user_knowledge.compute_user_knowledge(user["id"]).value("complexity") == 3
    assert auth.reset_user_knowledge(user["id"]) is True

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.entries == {}


def test_disabled_calibration_keeps_values_but_skips_prompt() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"], difficulty="Hard")
        _feedback(ride_id, user_id=user["id"], effort="too_hard")
    auth.set_user_knowledge_enabled(user["id"], False)

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.enabled is False
    assert knowledge.value("complexity") == 3
    assert knowledge.active_value("complexity") is None
    assert knowledge.as_prompt_block() is None
    merged, applied = user_knowledge.apply_knowledge_defaults({}, knowledge)
    assert merged == {}
    assert applied == []


def test_disabled_key_keeps_value_but_is_not_applied() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _ride(user["id"], difficulty="Hard")
        _feedback(ride_id, user_id=user["id"], effort="too_hard")
    assert user_knowledge.compute_user_knowledge(user["id"]).value("distance_flex_percent") is None

    assert auth.set_user_knowledge_key_enabled(user["id"], "complexity", False) is True
    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.key_enabled("complexity") is False
    assert knowledge.value("complexity") == 3
    assert knowledge.active_value("complexity") is None
    block = knowledge.as_prompt_block()
    assert block is not None
    assert "Preferred difficulty" not in block
    merged, applied = user_knowledge.apply_knowledge_defaults({}, knowledge)
    assert merged == {}
    assert applied == []

    assert auth.set_user_knowledge_key_enabled(user["id"], "complexity", True) is True
    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    assert knowledge.active_value("complexity") == 3
    block = knowledge.as_prompt_block()
    assert block is not None
    assert "Preferred difficulty" in block


def test_disabled_key_is_left_out_of_the_prompt_and_defaults() -> None:
    user = auth.create_user("rider", "password123")
    for fit in ("right", "too_long"):
        ride_id = _ride(user["id"], difficulty="Hard")
        _feedback(
            ride_id,
            user_id=user["id"],
            effort="too_hard",
            distance_fit=fit,
        )
    assert auth.set_user_knowledge_key_enabled(user["id"], "complexity", False) is True

    knowledge = user_knowledge.compute_user_knowledge(user["id"])
    block = knowledge.as_prompt_block()

    assert block is not None
    assert "Preferred difficulty" not in block
    assert "Distance tolerance" in block
    merged, applied = user_knowledge.apply_knowledge_defaults({}, knowledge)
    assert "complexity" not in merged
    assert "distance_flex_percent" in merged
    assert "complexity" not in applied
    assert "distance_flex_percent" in applied


def test_apply_defaults_only_fills_absent_arguments() -> None:
    entry = user_knowledge.KnowledgeEntry(
        label="Preferred difficulty", value=4, rationale="test", sample_size=3
    )
    knowledge = user_knowledge.RiderKnowledge(
        enabled=True,
        sample_size=3,
        entries={"complexity": entry},
    )

    merged, applied = user_knowledge.apply_knowledge_defaults({}, knowledge)
    assert merged["complexity"] == 4
    assert applied == ["complexity"]

    merged, applied = user_knowledge.apply_knowledge_defaults({"complexity": 2}, knowledge)
    assert merged["complexity"] == 2
    assert applied == []

    merged, applied = user_knowledge.apply_knowledge_defaults(
        {}, knowledge, protected=("complexity",)
    )
    assert "complexity" not in merged
    assert applied == []


def test_apply_defaults_uses_bike_and_zone_context() -> None:
    global_entry = user_knowledge.KnowledgeEntry(
        label="Preferred difficulty", value=4, rationale="global", sample_size=4
    )
    bike_entry = user_knowledge.KnowledgeEntry(
        label="Preferred difficulty", value=3, rationale="gravel", sample_size=2
    )
    zone_entry = user_knowledge.KnowledgeEntry(
        label="Preferred difficulty", value=2, rationale="zone", sample_size=3
    )
    knowledge = user_knowledge.RiderKnowledge(
        enabled=True,
        sample_size=9,
        entries={"complexity": global_entry},
        bike_entries={"gravel": {"complexity": bike_entry}},
        zone_entries={"colli euganei": {"complexity": zone_entry}},
    )

    merged, applied = user_knowledge.apply_knowledge_defaults({}, knowledge, bike_type="gravel")
    assert merged["complexity"] == 3
    assert applied == ["complexity"]

    merged, _ = user_knowledge.apply_knowledge_defaults(
        {}, knowledge, bike_type="gravel", zone="Colli Euganei, Italy"
    )
    assert merged["complexity"] == 2


def test_apply_defaults_skips_prompt_only_values() -> None:
    climb_entry = user_knowledge.KnowledgeEntry(
        label="Climb sensitivity", value="high", rationale="hilly", sample_size=2
    )
    sweat_entry = user_knowledge.KnowledgeEntry(
        label="Sweat rate", value=950, rationale="median", sample_size=2
    )
    knowledge = user_knowledge.RiderKnowledge(
        enabled=True,
        sample_size=4,
        entries={
            "climb_sensitivity": climb_entry,
            "sweat_rate_ml_per_hour": sweat_entry,
        },
    )

    merged, applied = user_knowledge.apply_knowledge_defaults({}, knowledge)

    assert merged == {}
    assert applied == []


def test_prompt_block_describes_the_active_context() -> None:
    entry = user_knowledge.KnowledgeEntry(
        label="Preferred difficulty", value=3, rationale="gravel feedback", sample_size=2
    )
    knowledge = user_knowledge.RiderKnowledge(
        enabled=True,
        sample_size=2,
        entries={},
        bike_entries={"gravel": {"complexity": entry}},
    )

    block = knowledge.as_prompt_block(bike_type="gravel", zone="Colli Euganei, Italy")

    assert block is not None
    assert "Context: gravel bike, area colli euganei" in block
    assert "3/5" in block


def test_prompt_block_states_that_explicit_requests_win() -> None:
    entry = user_knowledge.KnowledgeEntry(
        label="Distance tolerance", value=15, rationale="test", sample_size=3
    )
    knowledge = user_knowledge.RiderKnowledge(
        enabled=True, sample_size=3, entries={"distance_flex_percent": entry}
    )

    block = knowledge.as_prompt_block()

    assert block is not None
    assert "explicit request" in block.lower()
    assert "15%" in block


def _mud_mission_payload() -> dict[str, Any]:
    return {
        "conditions": {
            "mud_risk": {
                "status": "Success",
                "metadata": {"model_confidence": "low-medium", "model_confidence_reason": "base"},
                "environmental_context": {"soil_drainage_class": "clay"},
                "tactical_analysis": {
                    "mud_risk_numeric": 2.0,
                    "mud_risk_score": "Low",
                    "surface_type": "clay",
                    "traction_risk": {"level": "Low", "advice": "hardpack"},
                    "trail_damage_risk": {"level": "Low", "advice": "solid"},
                },
            }
        },
        "warnings": [],
    }


def test_mud_ground_truth_records_area_soil_centroid() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _mud_ride(user["id"], soil="clay", score="Low", latitude=44.17, longitude=8.34)
        _feedback(ride_id, user_id=user["id"], mud_actual="very_muddy")

    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    centroid = knowledge.terrain_centroids["finale ligure|clay"]
    assert centroid == pytest.approx((44.17, 8.34))


def test_apply_terrain_ground_truth_matches_nearby_point() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _mud_ride(user["id"], soil="clay", score="Low", latitude=44.17, longitude=8.34)
        _feedback(ride_id, user_id=user["id"], mud_actual="very_muddy")
    knowledge = user_knowledge.compute_user_knowledge(user["id"])
    result = _mud_mission_payload()

    changed = user_knowledge.apply_terrain_ground_truth(
        result, knowledge, latitude=44.18, longitude=8.35
    )

    assert changed is True
    tactical = result["conditions"]["mud_risk"]["tactical_analysis"]
    assert tactical["mud_risk_score"] == "Medium"
    assert any(w["code"] == "mud_ground_truth_wet_bias" for w in result["warnings"])


def test_apply_terrain_ground_truth_ignores_far_point_and_other_soil() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _mud_ride(user["id"], soil="clay", score="Low", latitude=44.17, longitude=8.34)
        _feedback(ride_id, user_id=user["id"], mud_actual="very_muddy")
    knowledge = user_knowledge.compute_user_knowledge(user["id"])

    far_result = _mud_mission_payload()
    assert (
        user_knowledge.apply_terrain_ground_truth(
            far_result, knowledge, latitude=45.50, longitude=9.50
        )
        is False
    )
    assert far_result["conditions"]["mud_risk"]["tactical_analysis"]["mud_risk_score"] == "Low"

    other_soil = _mud_mission_payload()
    assert (
        user_knowledge.apply_terrain_ground_truth(
            other_soil, knowledge, latitude=44.17, longitude=8.34, soil="sand"
        )
        is False
    )


def test_apply_terrain_ground_truth_zone_hint_wins_over_distance() -> None:
    user = auth.create_user("rider", "password123")
    for _ in range(2):
        ride_id = _mud_ride(user["id"], soil="clay", score="Low", latitude=44.17, longitude=8.34)
        _feedback(ride_id, user_id=user["id"], mud_actual="very_muddy")
    knowledge = user_knowledge.compute_user_knowledge(user["id"])
    result = _mud_mission_payload()

    changed = user_knowledge.apply_terrain_ground_truth(
        result,
        knowledge,
        zone="Finale Ligure, Italy",
        latitude=45.50,
        longitude=9.50,
    )

    assert changed is True


def test_resolve_knowledge_user_prefers_active_context_then_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = auth.create_user("first", "password123")
    second = auth.create_user("second", "password123")
    monkeypatch.delenv("BIKESCOUT_USER", raising=False)

    assert user_knowledge.resolve_knowledge_user() is None

    monkeypatch.setenv("BIKESCOUT_USER", "second")
    assert user_knowledge.resolve_knowledge_user() == second["id"]

    user_knowledge.set_active_knowledge_user(first["id"])
    assert user_knowledge.resolve_knowledge_user() == first["id"]


def test_resolve_knowledge_user_returns_single_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = auth.create_user("solo", "password123")
    monkeypatch.delenv("BIKESCOUT_USER", raising=False)

    assert user_knowledge.resolve_knowledge_user() == user["id"]
