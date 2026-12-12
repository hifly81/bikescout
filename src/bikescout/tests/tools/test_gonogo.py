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
from unittest.mock import patch

import pytest

from bikescout.tools.gonogo import (
    _duration_slots,
    apply_ground_truth_bias,
    calculate_ride_windows,
    _clean_weather_value,
    explain_verdict,
)


class TestPlanner:
    @pytest.fixture
    def mock_weather_data(self):
        return {
            "status": "Success",
            "tactical_forecast": [
                {"time": f"{h:02d}:00", "rain_prob": "0%", "wind": "10 km/h", "temp": "20C"}
                for h in range(24)
            ],
        }

    @patch("bikescout.tools.gonogo.get_weather_forecast")
    @patch("bikescout.tools.gonogo.get_mud_risk_analysis")
    def test_perfect_day_go_verdict(self, mock_mud, mock_weather, mock_weather_data):
        mock_weather.return_value = mock_weather_data
        mock_mud.return_value = {
            "status": "Success",
            "tactical_analysis": {"mud_risk_numeric": 0.0},
            "metadata": {"model_confidence": "low"},
        }

        result = calculate_ride_windows(41.9, 12.4, ride_duration_hours=2, surface_type="asphalt")

        assert result["status"] == "Success"
        assert result["planner_report"]["verdict"] == "GO"
        assert result["planner_report"]["tactical_color"] == "GREEN"
        mock_mud.assert_called_once_with(41.9, 12.4, "asphalt", target_date=None)

    @patch("bikescout.tools.gonogo.get_weather_forecast")
    @patch("bikescout.tools.gonogo.get_mud_risk_analysis")
    def test_night_ride_no_go(self, mock_mud, mock_weather, mock_weather_data):
        mock_weather.return_value = mock_weather_data
        mock_mud.return_value = {
            "status": "Success",
            "tactical_analysis": {"mud_risk_numeric": 0.0},
        }

        result = calculate_ride_windows(45.0, 9.0, ride_duration_hours=12, target_date="2026-12-21")

        assert result["planner_report"]["verdict"] == "NO-GO"
        assert "No safe daylight" in result["planner_report"]["environmental_briefing"]["message"]

    @patch("bikescout.tools.gonogo.get_weather_forecast")
    @patch("bikescout.tools.gonogo.get_mud_risk_analysis")
    def test_extreme_weather_penalties(self, mock_mud, mock_weather):
        mock_weather.return_value = {
            "status": "Success",
            "tactical_forecast": [
                {"time": f"{h:02d}:00", "rain_prob": 90, "wind": 50, "temp": 2} for h in range(24)
            ],
        }
        mock_mud.return_value = {
            "status": "Success",
            "tactical_analysis": {"mud_risk_numeric": 20.0},
        }

        result = calculate_ride_windows(45.0, 9.0, ride_duration_hours=2, surface_type="dirt")

        assert result["planner_report"]["tactical_color"] == "RED"
        assert result["planner_report"]["verdict"] == "NO-GO"
        assert result["planner_report"]["mud_risk_impact"] == "20.0mm"

    @patch("bikescout.tools.gonogo.get_weather_forecast")
    @patch("bikescout.tools.gonogo.get_mud_risk_analysis")
    def test_no_go_report_explains_the_reason(self, mock_mud, mock_weather):
        mock_weather.return_value = {
            "status": "Success",
            "tactical_forecast": [
                {"time": f"{h:02d}:00", "rain_prob": 88, "wind": 2, "temp": 13} for h in range(24)
            ],
        }
        mock_mud.return_value = {
            "status": "Success",
            "tactical_analysis": {"mud_risk_numeric": 38.55},
        }

        result = calculate_ride_windows(45.0, 9.0, ride_duration_hours=2, surface_type="dirt")

        message = result["planner_report"]["environmental_briefing"]["message"]
        assert result["planner_report"]["verdict"] == "NO-GO"
        assert message.startswith("No-Go:")
        assert "rain probability averages 88%" in message
        assert "mud index is 38.55 mm" in message

    @patch("bikescout.tools.gonogo.get_weather_forecast")
    @patch("bikescout.tools.gonogo.get_mud_risk_analysis")
    def test_go_report_explains_the_reason(self, mock_mud, mock_weather, mock_weather_data):
        mock_weather.return_value = mock_weather_data
        mock_mud.return_value = {
            "status": "Success",
            "tactical_analysis": {"mud_risk_numeric": 0.0},
        }

        result = calculate_ride_windows(41.9, 12.4, ride_duration_hours=2, surface_type="asphalt")

        message = result["planner_report"]["environmental_briefing"]["message"]
        assert result["planner_report"]["verdict"] == "GO"
        assert message.startswith("Go:")
        assert "no scored factor exceeds the comfort limits" in message

    @patch("bikescout.tools.gonogo.get_weather_forecast")
    @patch("bikescout.tools.gonogo.get_mud_risk_analysis")
    def test_mud_penalty_is_applied(self, mock_mud, mock_weather, mock_weather_data):
        mock_weather.return_value = mock_weather_data
        mock_mud.return_value = {
            "status": "Success",
            "tactical_analysis": {"mud_risk_numeric": 80.0},
        }

        result = calculate_ride_windows(45.0, 9.0, ride_duration_hours=2, surface_type="dirt")

        assert result["planner_report"]["verdict"] == "CAUTION"
        assert result["planner_report"]["mud_risk_impact"] == "80.0mm"

    @patch("bikescout.tools.gonogo.get_weather_forecast")
    @patch("bikescout.tools.gonogo.get_mud_risk_analysis")
    def test_mud_error_downgrades_go_to_caution(self, mock_mud, mock_weather, mock_weather_data):
        mock_weather.return_value = mock_weather_data
        mock_mud.return_value = {"status": "Error", "message": "mud unavailable"}

        result = calculate_ride_windows(41.9, 12.4, ride_duration_hours=2, surface_type="dirt")

        assert result["planner_report"]["verdict"] == "CAUTION"
        assert result["planner_report"]["mud_risk_impact"] == "Unavailable"
        assert result["planner_report"]["environmental_briefing"]["mud_available"] is False

    @patch("bikescout.tools.gonogo.get_weather_forecast")
    def test_weather_error_returns_actionable_error(self, mock_weather):
        mock_weather.return_value = {"status": "Error", "message": "provider down"}

        result = calculate_ride_windows(41.9, 12.4, ride_duration_hours=2)

        assert result["status"] == "Error"
        assert "Weather forecast unavailable" in result["message"]
        assert result["next_step"]

    @patch("bikescout.tools.gonogo.get_weather_forecast")
    @patch("bikescout.tools.gonogo.get_mud_risk_analysis")
    def test_duration_is_rounded_up(self, mock_mud, mock_weather, mock_weather_data):
        mock_weather.return_value = mock_weather_data
        mock_mud.return_value = {
            "status": "Success",
            "tactical_analysis": {"mud_risk_numeric": 0.0},
        }

        result = calculate_ride_windows(41.9, 12.4, ride_duration_hours=2.5, surface_type="asphalt")

        assert result["status"] == "Success"
        assert result["metadata"]["requested_duration_hours"] == 2.5
        # 2.5h should require 3 hourly slots, so window spans 2 hours difference in labels.
        start, end = result["planner_report"]["best_window"].split(" - ")
        assert int(end.split(":")[0]) - int(start.split(":")[0]) == 2

    def test_duration_slots_helper(self):
        assert _duration_slots(2.5, 24) == 3
        assert _duration_slots(0, 24) == 1
        assert _duration_slots(99, 5) == 5

    def test_weather_cleaning_utility(self):
        assert _clean_weather_value("25°C") == 25.0
        assert _clean_weather_value("10%") == 10.0
        assert _clean_weather_value("15 km/h") == 15.0
        assert _clean_weather_value(None) == 0.0
        assert _clean_weather_value("Invalid") == 0.0

    def test_explain_verdict_accepts_serialized_briefing(self):
        message = explain_verdict(
            "NO-GO",
            {
                "rain_avg": "88%",
                "wind_max": "50 km/h",
                "temp_avg": "2°C",
                "mud_score_mm": 20.0,
                "mud_available": True,
            },
            surface_type="dirt",
        )

        assert message.startswith("No-Go:")
        assert "rain probability averages 88%" in message
        assert "wind peaks at 50 km/h" in message
        assert "below the 10°C comfort threshold" in message
        assert "mud index is 20.00 mm" in message

    def test_explain_verdict_ignores_mud_on_asphalt(self):
        message = explain_verdict(
            "GO",
            {
                "rain_avg": "0%",
                "wind_max": "5 km/h",
                "temp_avg": "20°C",
                "mud_score_mm": 12.0,
                "mud_available": False,
            },
            surface_type="asphalt",
        )

        assert "mud" not in message.lower()

    def test_explain_verdict_does_not_invent_missing_values(self):
        message = explain_verdict("NO-GO", {}, surface_type="asphalt")

        assert "freezing" not in message.lower()
        assert "rain probability" not in message.lower()
        assert message.startswith("No-Go:")

    @patch("bikescout.tools.gonogo.sun")
    @patch("bikescout.tools.gonogo.get_weather_forecast")
    @patch("bikescout.tools.gonogo.get_mud_risk_analysis")
    def test_solar_visibility_exception(self, mock_mud, mock_weather, mock_sun, mock_weather_data):
        mock_sun.side_effect = Exception("Astral calculation failed")
        mock_weather.return_value = mock_weather_data
        mock_mud.return_value = {
            "status": "Success",
            "tactical_analysis": {"mud_risk_numeric": 0.0},
        }

        result = calculate_ride_windows(41.9, 12.4, ride_duration_hours=2, surface_type="asphalt")

        assert result["status"] == "Success"
        assert result["metadata"]["solar_window"] == "7:00 - 18:00"

    @patch("bikescout.tools.gonogo.get_weather_forecast")
    @patch("bikescout.tools.gonogo.get_mud_risk_analysis")
    def test_malformed_forecast_hour_skips(self, mock_mud, mock_weather):
        malformed_forecast = {
            "tactical_forecast": [
                {"time": "ORARIO_NON_VALIDO", "rain_prob": 0, "wind": 10, "temp": 20},
                {"time": "12:00", "rain_prob": 0, "wind": 10, "temp": 20},
                {"time": "13:00", "rain_prob": 0, "wind": 10, "temp": 20},
            ]
        }
        mock_weather.return_value = malformed_forecast
        mock_mud.return_value = {"tactical_analysis": {"mud_risk_numeric": 0.0}}

        result = calculate_ride_windows(41.9, 12.4, ride_duration_hours=2, surface_type="asphalt")

        assert result["status"] == "Success"
        assert result["planner_report"]["best_window"] == "12:00 - 13:00"

    @patch("bikescout.tools.gonogo.get_weather_forecast")
    @patch("bikescout.tools.gonogo.get_mud_risk_analysis")
    def test_scoring_extreme_cold(self, mock_mud, mock_weather):
        freezing_weather = {
            "tactical_forecast": [
                {"time": f"{h:02d}:00", "rain_prob": 0, "wind": 10, "temp": -5} for h in range(24)
            ]
        }
        mock_weather.return_value = freezing_weather
        mock_mud.return_value = {"tactical_analysis": {"mud_risk_numeric": 0.0}}

        result = calculate_ride_windows(41.9, 12.4, ride_duration_hours=2, surface_type="asphalt")

        assert result["status"] == "Success"
        assert result["planner_report"]["tactical_color"] in ["YELLOW", "RED"]

    @patch("bikescout.tools.gonogo.get_weather_forecast")
    @patch("bikescout.tools.gonogo.get_mud_risk_analysis")
    def test_scoring_extreme_heat(self, mock_mud, mock_weather):
        scorching_weather = {
            "tactical_forecast": [
                {"time": f"{h:02d}:00", "rain_prob": 0, "wind": 10, "temp": 38} for h in range(24)
            ]
        }
        mock_weather.return_value = scorching_weather
        mock_mud.return_value = {"tactical_analysis": {"mud_risk_numeric": 0.0}}

        result = calculate_ride_windows(41.9, 12.4, ride_duration_hours=2, surface_type="asphalt")

        assert result["status"] == "Success"
        assert result["planner_report"]["tactical_color"] in ["YELLOW", "RED"]

    def test_calculate_ride_windows_global_exception(self):
        result = calculate_ride_windows(41.9, 12.4, target_date="not-a-valid-date-string")

        assert result["status"] == "Error"
        assert "Tactical Planner failed" in result["message"]


def _gonogo_result(score: str, verdict: str, color: str, mud_mm: str) -> dict[str, Any]:
    try:
        mud_score = float(mud_mm.removesuffix("mm"))
    except ValueError:
        mud_score = None
    return {
        "status": "Success",
        "metadata": {"surface_type": "clay", "mud_model_confidence": "low-medium"},
        "planner_report": {
            "verdict": verdict,
            "tactical_color": color,
            "confidence_score": score,
            "best_window": "09:00 - 11:00",
            "environmental_briefing": {
                "message": "Caution: mud index is 2.00 mm",
                "mud_score_mm": mud_score,
                "mud_available": mud_score is not None,
            },
            "mud_risk_impact": mud_mm,
        },
    }


def test_apply_ground_truth_bias_escalates_mud_and_recomputes_verdict() -> None:
    result = _gonogo_result("76.0/100", "GO", "GREEN", "2.00mm")

    changed = apply_ground_truth_bias(result, wetter=True)

    assert changed is True
    report = result["planner_report"]
    assert report["mud_risk_impact"] == "4.00mm"
    assert report["mud_risk_impact_baseline"] == "2.00mm"
    assert report["confidence_score"] == "74.8/100"
    assert report["confidence_score_baseline"] == "76.0/100"
    assert report["verdict"] == "CAUTION"
    assert report["verdict_baseline"] == "GO"
    assert report["tactical_color"] == "YELLOW"
    assert report["environmental_briefing"]["mud_score_mm"] == 4.0
    assert "wetter than forecast" in report["environmental_briefing"]["message"]
    assert result["metadata"]["mud_model_confidence"] == "low"
    assert result["metadata"]["ground_truth_bias"] == "wetter_than_forecast"


def test_apply_ground_truth_bias_bounded_at_extreme() -> None:
    result = _gonogo_result("90.0/100", "GO", "GREEN", "25.00mm")

    changed = apply_ground_truth_bias(result, wetter=True)

    assert changed is True
    report = result["planner_report"]
    assert report["mud_risk_impact"] == "25.00mm"
    assert "mud_risk_impact_baseline" not in report
    assert report["verdict"] == "GO"
    assert result["metadata"]["mud_model_confidence"] == "low"
    assert result["metadata"]["ground_truth_threshold_shift"] == "one_category_lower"


def test_apply_ground_truth_bias_ignores_dry_bias_and_unavailable_mud() -> None:
    wetter = False
    dry_result = _gonogo_result("80.0/100", "GO", "GREEN", "10.00mm")
    unavailable = _gonogo_result("80.0/100", "GO", "GREEN", "Unavailable")

    assert apply_ground_truth_bias(dry_result, wetter=wetter) is False
    assert dry_result["planner_report"]["mud_risk_impact"] == "10.00mm"
    assert apply_ground_truth_bias(unavailable, wetter=True) is False
    assert unavailable["planner_report"]["mud_risk_impact"] == "Unavailable"


def test_apply_ground_truth_bias_is_idempotent_and_records_baselines() -> None:
    result = _gonogo_result("76.0/100", "GO", "GREEN", "2.00mm")

    assert apply_ground_truth_bias(result, wetter=True, rationale="2 of 2 rides wetter") is True
    assert apply_ground_truth_bias(result, wetter=True) is False

    report = result["planner_report"]
    assert report["mud_risk_impact"] == "4.00mm"
    assert result["metadata"]["mud_risk_impact_baseline"] == "2.00mm"
    assert result["metadata"]["confidence_score_baseline"] == "76.0/100"
    assert result["metadata"]["verdict_baseline"] == "GO"
    assert result["metadata"]["ground_truth_rationale"] == "2 of 2 rides wetter"


def test_apply_ground_truth_bias_skips_asphalt_surface() -> None:
    result = _gonogo_result("76.0/100", "GO", "GREEN", "2.00mm")
    result["metadata"]["surface_type"] = "asphalt"

    assert apply_ground_truth_bias(result, wetter=True) is False
    assert result["planner_report"]["mud_risk_impact"] == "2.00mm"
