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

from datetime import date, timedelta

from typing import Any, cast
from unittest.mock import patch

import pytest

from bikescout import auth, ride_log
from bikescout.mcp_server import (
    _ride_window_temperature,
    analyze_gpx_track,
    check_trail_weather,
    geocode_location,
    hydration_scout,
    ride_window_planner,
    trail_scout,
    trail_scout_simple,
)
from bikescout.schemas import (
    BikeSetup,
    FullMissionBriefingResponse,
    MissionConstraints,
    RiderProfile,
)


class TestMcpServer:
    @patch("bikescout.mcp_server.get_coordinates")
    def test_geocode_location(self, m_geo):
        m_geo.return_value = {
            "status": "Success",
            "lat": 46.54,
            "lon": 11.67,
            "display_name": "Passo Gardena",
            "importance": 0.8,
            "place_class": "peak",
            "place_type": "mountain",
        }

        response = geocode_location("Passo Gardena")

        assert response.status == "Success"
        assert response.lat == 46.54

    @patch("bikescout.mcp_server.get_complete_trail_scout")
    @patch("bikescout.mcp_server.ORS_API_KEY", "mocked_valid_api_key")
    def test_trail_scout_simple_success(self, m_scout):
        m_scout.return_value = {
            "status": "Success",
            "info": {
                "distance_km": 30.0,
                "ascent_m": 500,
                "difficulty": "Moderate",
                "route_type": "circular",
                "surface_analysis": {
                    "mud_risk": "Low",
                    "traction_level": "High",
                    "profile_used": "cycling-mountain",
                    "metadata": {"source": "ORS"},
                    "tactical_briefing": {
                        "status": "Optimal",
                        "description": "Dry and fast conditions expected.",
                        "distance_km": 30.0,
                        "elevation_gain_m": 500.0,
                        "climb_category": "HC",
                        "avg_gradient": "5.5%",
                        "avg_climb_gradient": "7.2%",
                        "mud_intelligence": {
                            "status": "Dry",
                            "saturation_level": "None",
                            "briefing": "No saturation detected",
                            "score": 0.0,
                            "label": "Dusty",
                            "traction_risk": "Low",
                            "trail_damage_risk": "None",
                            "dry_time_eta": "0h",
                            "safety_advice": "Perfect grip",
                        },
                    },
                    "mechanical_setup": {
                        "compatible": True,
                        "setup_details": {
                            "wheel_label": '29"',
                            "tire_width_mm": 58,
                            "rim_internal_width_mm": 25,
                            "casing_type": "trail",
                            "tubeless": True,
                            "psi_front": 19.9,
                            "psi_rear": 25.4,
                            "bar_front": 1.37,
                            "bar_rear": 1.75,
                            "strategy": "Standard",
                            "load_split": {"front": 0.4, "rear": 0.6},
                            "knob_choice": "All-Terrain / Trail",
                            "tactical_display": '29" wheels | F: 19.9 PSI | R: 25.4 PSI',
                        },
                        "bike_type": "mtb",
                        "safety_warnings": [],
                    },
                    "surface_breakdown": [
                        {"type": "dirt", "percentage": "80%"},
                        {"type": "gravel", "percentage": "20%"},
                    ],
                },
            },
            "conditions": {
                "reference_conditions": {"temp": 20.0, "wind_speed": 10.0},
                "tactical_forecast": [],
                "max_temp_detected": "20.0°C",
            },
            "logistics": {
                "nutrition_plan": {
                    "status": "Success",
                    "mission_nutrition_briefing": {
                        "fluids": {"ml_per_hour": 500},
                        "carbohydrates": {"grams_per_hour": 60},
                        "electrolytes": {"tablets_per_hour": 1},
                        "tactical_advice": ["Drink often"],
                    },
                },
                "water_points": [],
            },
            "gpx_stats": {"points": 150, "healed_segments": 0},
            "map_path": "map.png",
            "gpx_export_path": "route.gpx",
            "elevation_profile_path": "profile.png",
            "mcp_resource_uri_map": "bikescout://maps/map.png",
            "mcp_resource_uri_gpx": "bikescout://gpx/route.gpx",
            "mcp_resource_uri_elevation_profile": "bikescout://altimetry/profile.png",
            "elevation_source": "Elevation data: ORS-compatible routing (HeiGIT)",
            "elevation_samples_total": 120,
            "elevation_samples_interpolated": 4,
            "elevation_uncertainty": "4 of 120 elevation samples estimated from neighbours.",
            "elevation_error": None,
        }

        response = trail_scout(
            latitude=45.0,
            longitude=9.0,
            rider=cast(Any, None),
            bike=cast(Any, None),
            mission=cast(Any, None),
        )

        assert response.status == "Success"
        assert response.info is not None
        assert response.info.distance_km == 30.0
        assert response.elevation_source == "Elevation data: ORS-compatible routing (HeiGIT)"
        assert response.elevation_samples_total == 120
        assert response.elevation_samples_interpolated == 4
        assert response.elevation_uncertainty == (
            "4 of 120 elevation samples estimated from neighbours."
        )
        assert response.elevation_error is None

    @patch("bikescout.mcp_server.get_complete_trail_scout")
    @patch("bikescout.mcp_server.ORS_API_KEY", "mocked_valid_api_key")
    def test_trail_scout_forwards_ride_window(self, m_scout):
        m_scout.return_value = {"status": "Success"}

        response = trail_scout(
            latitude=45.0,
            longitude=9.0,
            rider=cast(Any, None),
            bike=cast(Any, None),
            mission=cast(Any, None),
            weather_window_start_hour=9,
            weather_window_end_hour=11,
        )

        assert response.status == "Success"
        assert m_scout.call_args.kwargs["weather_window_start"] == 9
        assert m_scout.call_args.kwargs["weather_window_end"] == 11

    @patch("bikescout.mcp_server.get_complete_trail_scout")
    @patch("bikescout.mcp_server.ORS_API_KEY", None)
    def test_trail_scout_missing_api_key_error(self, m_scout):

        response = trail_scout(
            latitude=45.0,
            longitude=9.0,
            rider=cast(Any, None),
            bike=cast(Any, None),
            mission=cast(Any, None),
        )

        m_scout.assert_not_called()
        assert response.status == "Error"

    @patch("bikescout.mcp_server.get_weather_forecast")
    @patch("bikescout.mcp_server.get_nutrition_plan")
    def test_hydration_scout_flow(self, m_nut, m_weather):
        m_weather.return_value = {
            "tactical_forecast": [
                {"time": "09:00", "temp": 22.0},
                {"time": "10:00", "temp": 28.0},
                {"time": "18:00", "temp": 34.0},
            ],
            "metadata": {"date_analyzed": "2026-06-15", "target_time_local": "09:00"},
            "reference_conditions": {"temp": 22.0},
        }

        m_nut.return_value = {
            "status": "Success",
            "mission_nutrition_briefing": {
                "fluids": {"total_ml": 1600, "ml_per_hour": 800},
                "carbohydrates": {"total_grams": 180, "grams_per_hour": 90},
                "electrolytes": {"salts_mg": 1200, "tablets_per_hour": 1},
                "tactical_advice": [
                    "Drink early and often due to 28°C heat.",
                    "Pre-hydrate with 500ml of electrolytes 1 hour before start.",
                ],
                "data_basis": "Measured sweat rate used.",
                "estimate_confidence": "moderate",
                "uncertainty_note": "Sodium remains self-reported.",
                "inputs_used": {"sweat_rate_ml_per_hour": 900.0},
                "references": ["ACSM 2009"],
            },
        }

        response = hydration_scout(
            lat=45.0,
            lon=9.0,
            duration_hours=2.0,
            sweat_rate_ml_per_hour=900.0,
            relative_humidity_pct=65.0,
        )

        assert response.weather_context.max_temp_detected == "28.0°C"
        assert response.weather_context.temperature_basis == "ride_window"
        assert "Drink early" in response.mission_nutrition_briefing.tactical_advice[0]
        assert response.mission_nutrition_briefing.estimate_confidence == "moderate"
        called_args = m_nut.call_args.kwargs
        assert called_args["temperature_basis"] == "ride_window"
        assert called_args["sweat_rate_ml_per_hour"] == 900.0
        assert called_args["relative_humidity_pct"] == 65.0

    def test_ride_window_temperature_ignores_daily_peak(self):
        weather = {
            "metadata": {"target_time_local": "09:00"},
            "tactical_forecast": [
                {"time": "09:00", "temp": 21.0},
                {"time": "10:00", "temp": 25.5},
                {"time": "17:00", "temp": 36.0},
            ],
            "reference_conditions": {"temp": 21.0},
        }
        assert _ride_window_temperature(weather, 2.0) == (25.5, "ride_window")

    def test_ride_window_temperature_falls_back_to_reference(self):
        weather = {
            "metadata": {},
            "tactical_forecast": [{"temp": 30.0}],
            "reference_conditions": {"temp": 18.0},
        }
        assert _ride_window_temperature(weather, 2.0) == (18.0, "reference_fallback")
        assert _ride_window_temperature({}, 2.0) == (20.0, "default")

    @patch("bikescout.mcp_server.get_weather_forecast")
    @patch("bikescout.mcp_server.get_nutrition_plan")
    def test_hydration_scout_exposes_input_error(self, m_nut, m_weather):
        m_weather.return_value = {
            "tactical_forecast": [{"time": "09:00", "temp": 22.0}],
            "metadata": {"date_analyzed": "2026-06-15", "target_time_local": "09:00"},
        }
        m_nut.return_value = {
            "status": "Error",
            "error_message": "duration_hours must be between 0.1 and 24; got 0.",
        }

        response = hydration_scout(lat=45.0, lon=9.0, duration_hours=0.0)

        assert response.status == "Error"
        assert response.error_message == "duration_hours must be between 0.1 and 24; got 0."

    @patch("bikescout.mcp_server.analyze_track")
    def test_analyze_gpx_track(self, m_analyze):
        m_analyze.return_value = {
            "status": "Success",
            "mode": "ROAD",
            "target_date": "2026-05-08",
            "track_metrics": {"distance_km": 50.5, "total_ascent": 800},
            "climb_analysis": [],
            "performance_simulation": [],
            "tactical_alerts": [],
            "planning_tools": {
                "weather": {"temp": "20°C"},
                "nutrition": "Standard Plan",
                "mud_risk": "None",
            },
            "pre_climb_positioning": [],
            "tactical_action_zones": [],
            "report_path": "/tmp/race_report.pdf",
        }

        response = analyze_gpx_track(gpx_url="https://tour.com/stage1.gpx", report=True)

        assert response.status == "Success"
        assert response.track_metrics["distance_km"] == 50.5
        assert response.mode == "ROAD"

        expected_target_date = (date.today() + timedelta(days=1)).isoformat()
        m_analyze.assert_called_once_with(
            gpx_url="https://tour.com/stage1.gpx",
            rider_weight_kg=75,
            rider_gender="male",
            rider_fitness_level="intermediate",
            sweat_profile="standard",
            bike_weight_kg=8.5,
            pro_intensity=1.3,
            activity_type="road",
            target_date=expected_target_date,
            start_hour=None,
            end_hour=None,
            report=True,
        )

    def test_trail_scout_simple_error_handling(self, capsys):
        with patch(
            "bikescout.mcp_server.RiderProfile",
            side_effect=ValueError("Validation Error"),
        ):
            response = trail_scout_simple(latitude=45.0, longitude=9.0)

        assert response.status == "Error"
        captured = capsys.readouterr()
        assert "status=Error" in captured.err
        assert "Traceback (most recent call last)" in captured.err
        assert "Validation Error" in captured.err

    @patch("bikescout.mcp_server.trail_scout")
    def test_trail_scout_simple_returns_delegated_error(self, m_trail_scout, capsys):
        m_trail_scout.return_value = FullMissionBriefingResponse.model_validate(
            {"payload_version": "1.0", "status": "Error"}
        )

        response = trail_scout_simple(latitude=45.0, longitude=9.0)

        assert response.status == "Error"
        assert capsys.readouterr().err == ""

    @patch("bikescout.mcp_server.trail_scout")
    def test_trail_scout_simple_forwards_ride_window(self, m_trail_scout):
        m_trail_scout.return_value = FullMissionBriefingResponse.model_validate(
            {"payload_version": "1.0", "status": "Success"}
        )

        response = trail_scout_simple(
            latitude=45.0,
            longitude=9.0,
            weather_window_start_hour=8,
            weather_window_end_hour=12,
        )

        assert response.status == "Success"
        kwargs = m_trail_scout.call_args.kwargs
        assert kwargs["weather_window_start_hour"] == 8
        assert kwargs["weather_window_end_hour"] == 12

    @patch("bikescout.mcp_server.get_complete_trail_scout")
    @patch("bikescout.mcp_server.ORS_API_KEY", "mocked_valid_api_key")
    def test_trail_scout_simple_logs_service_error_reason(self, m_scout, capsys):
        m_scout.return_value = {
            "status": "Error",
            "error_message": "Master Orchestrator failed: network down",
            "error_traceback": "Traceback (most recent call last): network down",
        }

        response = trail_scout_simple(latitude=45.0, longitude=9.0)

        assert response.status == "Error"
        captured = capsys.readouterr()
        assert "status=Error" in captured.err
        assert "Reason: Master Orchestrator failed: network down" in captured.err

    @pytest.mark.parametrize(
        ("service_target", "tool_call", "tool_name", "message"),
        [
            (
                "bikescout.mcp_server.get_coordinates",
                lambda: geocode_location("Nowhere"),
                "geocode_location",
                "Location not found.",
            ),
            (
                "bikescout.mcp_server.get_weather_forecast",
                lambda: check_trail_weather(lat=45.0, lon=9.0),
                "check_trail_weather",
                "Weather API down.",
            ),
            (
                "bikescout.mcp_server.calculate_ride_windows",
                lambda: ride_window_planner(lat=45.0, lon=9.0),
                "ride_window_planner",
                "No daylight available.",
            ),
            (
                "bikescout.mcp_server.get_weather_forecast",
                lambda: hydration_scout(lat=45.0, lon=9.0),
                "hydration_scout",
                "Weather API down.",
            ),
            (
                "bikescout.mcp_server.analyze_track",
                lambda: analyze_gpx_track(gpx_url="bad.gpx"),
                "analyze_gpx_track",
                "Invalid GPX file.",
            ),
        ],
    )
    def test_tools_log_service_error_reason(
        self, service_target, tool_call, tool_name, message, capsys
    ):
        with patch(service_target, return_value={"status": "Error", "message": message}):
            response = tool_call()

        assert response.status == "Error"
        captured = capsys.readouterr()
        assert f"{tool_name} failed with status=Error" in captured.err
        assert f"Reason: {message}" in captured.err

    @pytest.mark.parametrize(
        ("service_target", "tool_call", "tool_name"),
        [
            (
                "bikescout.mcp_server.get_coordinates",
                lambda: geocode_location("Somewhere"),
                "geocode_location",
            ),
            (
                "bikescout.mcp_server.get_weather_forecast",
                lambda: check_trail_weather(lat=45.0, lon=9.0),
                "check_trail_weather",
            ),
            (
                "bikescout.mcp_server.calculate_ride_windows",
                lambda: ride_window_planner(lat=45.0, lon=9.0),
                "ride_window_planner",
            ),
            (
                "bikescout.mcp_server.get_weather_forecast",
                lambda: hydration_scout(lat=45.0, lon=9.0),
                "hydration_scout",
            ),
            (
                "bikescout.mcp_server.analyze_track",
                lambda: analyze_gpx_track(gpx_url="bad.gpx"),
                "analyze_gpx_track",
            ),
        ],
    )
    def test_tools_log_exception_traceback(self, service_target, tool_call, tool_name, capsys):
        with patch(service_target, side_effect=RuntimeError("boom")):
            response = tool_call()

        assert response.status == "Error"
        captured = capsys.readouterr()
        assert f"{tool_name} failed with status=Error" in captured.err
        assert "Traceback (most recent call last)" in captured.err
        assert "RuntimeError: boom" in captured.err

    @patch("bikescout.mcp_server.get_complete_trail_scout")
    @patch("bikescout.mcp_server.ORS_API_KEY", "mocked_valid_api_key")
    def test_trail_scout_logs_exception_traceback(self, m_scout, capsys):
        m_scout.side_effect = RuntimeError("routing exploded")

        response = trail_scout(
            latitude=45.0,
            longitude=9.0,
            rider=RiderProfile(
                weight_kg=75.0,
                gender="male",
                fitness_level="intermediate",
                sweat_profile="standard",
            ),
            bike=BikeSetup(
                bike_type="mtb",
                tire_size="29",
                tire_width_mm=54,
                rim_internal_width_mm=25,
                casing_type="trail",
                tubeless=True,
                is_ebike=False,
                battery_wh=625,
                motor_power_limit_w=None,
            ),
            mission=MissionConstraints(
                total_length_km=30,
                profile="cycling-mountain",
                surface_preference="neutral",
                complexity=3,
                seed=42,
                assist_mode="Eco",
                direction_bias=[],
                avoid_urban=False,
                prefer_rural=False,
                distance_flex_percent=10,
                priority_mode="balanced",
            ),
        )

        assert response.status == "Error"
        captured = capsys.readouterr()
        assert "trail_scout failed with status=Error" in captured.err
        assert "Traceback (most recent call last)" in captured.err
        assert "RuntimeError: routing exploded" in captured.err


def _seed_mud_ground_truth(user_id: int, *, latitude: float, longitude: float) -> None:
    for _ in range(2):
        ride_id = ride_log.save_ride(
            user_id=user_id,
            prompt="Mud ride",
            briefing="Briefing",
            result={
                "status": "Success",
                "info": {"distance_km": 30.0, "ascent_m": 300, "difficulty": "Moderate"},
                "conditions": {
                    "mud_risk": {
                        "status": "Success",
                        "metadata": {"model_confidence": "low"},
                        "tactical_analysis": {"mud_risk_score": "Low", "surface_type": "clay"},
                        "environmental_context": {"soil_drainage_class": "clay"},
                    }
                },
            },
            bike_type="mtb",
            location_name="Finale Ligure, Italy",
            raw_args={"latitude": latitude, "longitude": longitude},
        )
        ride_log.save_feedback(
            ride_id,
            user_id=user_id,
            route_fit="matched",
            conditions="as_forecast",
            fueling="right",
            mud_actual="very_muddy",
            rating=4,
        )


def _gonogo_payload() -> dict[str, Any]:
    return {
        "status": "Success",
        "metadata": {"surface_type": "clay", "mud_model_confidence": "low-medium"},
        "planner_report": {
            "verdict": "GO",
            "tactical_color": "GREEN",
            "confidence_score": "76.0/100",
            "best_window": "09:00 - 11:00",
            "environmental_briefing": {"message": "Caution: mud index is 2.00 mm"},
            "mud_risk_impact": "2.00mm",
        },
    }


@patch("bikescout.mcp_server.calculate_ride_windows")
def test_ride_window_planner_applies_local_ground_truth(
    m_calc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BIKESCOUT_USER", raising=False)
    user = auth.create_user("rider", "password123")
    _seed_mud_ground_truth(user["id"], latitude=44.17, longitude=8.34)
    m_calc.return_value = _gonogo_payload()

    response = ride_window_planner(lat=44.17, lon=8.34, surface_type="clay")

    assert response.status == "Success"
    assert response.planner_report is not None
    assert response.planner_report.mud_risk_impact == "4.00mm"
    assert response.metadata["ground_truth_bias"] == "wetter_than_forecast"
    assert response.metadata["mud_risk_impact_baseline"] == "2.00mm"


@patch("bikescout.mcp_server.get_complete_trail_scout")
@patch("bikescout.mcp_server.ORS_API_KEY", "mocked_valid_api_key")
def test_trail_scout_applies_local_ground_truth(
    m_scout: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BIKESCOUT_USER", raising=False)
    user = auth.create_user("rider", "password123")
    _seed_mud_ground_truth(user["id"], latitude=44.17, longitude=8.34)
    m_scout.return_value = {
        "status": "Success",
        "info": {
            "route_type": "circular",
            "distance_km": 30.0,
            "ascent_m": 500,
            "difficulty": "Moderate",
        },
        "conditions": {
            "max_temp_detected": "20.0°C",
            "mud_risk": {
                "status": "Success",
                "metadata": {
                    "model_confidence": "low-medium",
                    "model_confidence_reason": "base",
                },
                "environmental_context": {"soil_drainage_class": "clay"},
                "tactical_analysis": {
                    "surface_type": "clay",
                    "mud_risk_numeric": 2.0,
                    "mud_risk_score": "Low",
                    "traction_risk": {"level": "Low", "advice": "hardpack"},
                    "trail_damage_risk": {"level": "Low", "advice": "solid"},
                    "dry_time_eta": "2h",
                },
            },
        },
    }

    response = trail_scout(
        latitude=44.17,
        longitude=8.34,
        rider=cast(Any, None),
        bike=cast(Any, None),
        mission=cast(Any, None),
    )

    assert response.status == "Success"
    assert response.conditions is not None
    assert response.conditions.mud_risk is not None
    tactical = response.conditions.mud_risk.tactical_analysis
    assert tactical is not None
    assert tactical.mud_risk_score == "Medium"
    assert response.conditions.mud_risk.metadata["ground_truth_bias"] == "wetter_than_forecast"
    assert any(w["code"] == "mud_ground_truth_wet_bias" for w in response.warnings)
