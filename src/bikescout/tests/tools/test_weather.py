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

import zoneinfo
from datetime import datetime
from typing import Any, cast

import pytest
import requests

import bikescout.tools.weather as weather_module
from bikescout.tools.weather import (
    WeatherConfig,
    WeatherDataError,
    WeatherService,
    apply_weather_windowing,
    describe_weather_code,
    get_safety_advice,
    get_weather_forecast,
    ride_window_temperature,
    unavailable_safety_advice,
)


class FakeTimezoneFinder:
    def __init__(self, tz_name="UTC"):
        self.tz_name = tz_name

    def timezone_at(self, lng, lat):
        return self.tz_name


class FakeResponse:
    def __init__(self, payload=None, raise_exc=None):
        self.payload = payload if payload is not None else {}
        self.raise_exc = raise_exc

    def raise_for_status(self):
        if self.raise_exc:
            raise self.raise_exc

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, response=None, exc=None):
        self.response = response
        self.exc = exc
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        if self.exc:
            raise self.exc
        return self.response


@pytest.fixture
def fixed_now():
    def _now(tz):
        return datetime(2026, 6, 3, 11, 30, 0, tzinfo=tz)

    return _now


@pytest.fixture
def service(fixed_now):
    return WeatherService(
        config=WeatherConfig(),
        requests_session=FakeSession(),
        timezone_finder=FakeTimezoneFinder("UTC"),
        now_func=fixed_now,
    )


def test_get_safety_advice_not_recommended():
    result = get_safety_advice(
        app_temp=10, rain_prob=10, rain_mm=12.0, wind_speed=20, wind_gusts=20
    )
    assert result["status"] == "NOT RECOMMENDED"
    assert "rain above 10 mm or wind risk score above 55" in result["message"]


def test_get_safety_advice_caution():
    result = get_safety_advice(app_temp=10, rain_prob=10, rain_mm=3.0, wind_speed=20, wind_gusts=20)
    assert result["status"] == "CAUTION"
    assert "rain above 2 mm or wind risk score above 35" in result["message"]


def test_get_safety_advice_watch():
    result = get_safety_advice(app_temp=10, rain_prob=40, rain_mm=0.0, wind_speed=20, wind_gusts=20)
    assert result["status"] == "WATCH"
    assert "rain probability above 30% or wind speed above 25 km/h" in result["message"]


def test_get_safety_advice_clear_and_gear_ranges():
    cold = get_safety_advice(app_temp=0, rain_prob=0, rain_mm=0.0, wind_speed=5, wind_gusts=5)
    mild = get_safety_advice(app_temp=10, rain_prob=0, rain_mm=0.0, wind_speed=5, wind_gusts=5)
    warm = get_safety_advice(app_temp=20, rain_prob=0, rain_mm=0.0, wind_speed=5, wind_gusts=5)
    hot = get_safety_advice(app_temp=30, rain_prob=0, rain_mm=0.0, wind_speed=5, wind_gusts=5)

    assert cold["gear_advice"].startswith("Deep Winter")
    assert mild["gear_advice"].startswith("Spring/Fall")
    assert warm["gear_advice"].startswith("Standard")
    assert hot["gear_advice"].startswith("High Summer")
    assert warm["status"] == "CLEAR"
    assert "rain up to 2 mm" in warm["message"]
    assert "wind risk score up to 35" in warm["message"]
    assert "not a Go/No-Go verdict" in warm["message"]


def test_resolve_timezone_name(service):
    assert service._resolve_timezone_name(45.0, 10.0) == "UTC"


def test_resolve_timezone_name_fallback_to_utc(fixed_now):
    service = WeatherService(
        config=WeatherConfig(),
        requests_session=FakeSession(),
        timezone_finder=FakeTimezoneFinder(cast(Any, None)),
        now_func=fixed_now,
    )
    assert service._resolve_timezone_name(45.0, 10.0) == "UTC"


def test_target_datetime_with_target_date(service):
    tz = zoneinfo.ZoneInfo("UTC")
    result = service._target_datetime(tz, "2026-06-10", 9)
    assert result == datetime(2026, 6, 10, 9, 0, 0, tzinfo=tz)


def test_target_datetime_without_target_date(service, fixed_now):
    tz = zoneinfo.ZoneInfo("UTC")
    result = service._target_datetime(tz, None, 9)
    assert result == datetime(2026, 6, 3, 9, 0, 0, tzinfo=tz)


def test_build_forecast_params(service):
    tz_name = "UTC"
    dt = datetime(2026, 6, 3, 9, 0, 0)
    params = service._build_forecast_params(45.0, 10.0, tz_name, dt)

    assert params["latitude"] == 45.0
    assert params["longitude"] == 10.0
    assert params["timezone"] == "UTC"
    assert params["start_date"] == "2026-06-03"
    assert params["end_date"] == "2026-06-03"


def test_worst_case_safety_advice_uses_peak_wind_hour(service):
    forecast = [
        {
            "time": "09:00",
            "temp": "20",
            "app_temp": "19",
            "rain_prob": "80",
            "rain_mm": "0.4",
            "wind": "18.8",
            "gusts": "62.3",
        },
        {
            "time": "10:00",
            "temp": "13",
            "app_temp": "9",
            "rain_prob": "93",
            "rain_mm": "2.4",
            "wind": "26.6",
            "gusts": "108.7",
        },
    ]

    advice = service._worst_case_safety_advice(forecast)

    assert advice["status"] == "NOT RECOMMENDED"
    assert advice["wind_risk_score"] == round((26.6 * 0.4) + (108.7 * 0.6), 1)
    assert advice["gear_advice"].startswith("Spring/Fall")


def test_worst_case_safety_advice_empty_forecast_is_unavailable(service):
    advice = service._worst_case_safety_advice([])

    assert advice["status"] == "UNAVAILABLE"
    assert "No weather verdict was produced" in advice["message"]
    assert "safe conditions are not implied" in advice["message"]
    assert advice["wind_risk_score"] is None
    assert advice["gear_advice"] is None


def test_unavailable_safety_advice_never_claims_safe_conditions():
    advice = unavailable_safety_advice("provider returned no hourly data")

    assert advice["status"] == "UNAVAILABLE"
    assert "provider returned no hourly data" in advice["message"]
    assert "safe conditions are not implied" in advice["message"]


def test_describe_weather_code_maps_wmo_and_preserves_missing():
    assert describe_weather_code(95) == (95, "Thunderstorm")
    assert describe_weather_code(999) == (999, "Unclassified weather code")
    assert describe_weather_code(None) == (None, None)
    with pytest.raises(WeatherDataError):
        describe_weather_code("bad")


def test_reference_index_found(service):
    hourly = {"time": ["2026-06-03T08:00", "2026-06-03T09:00"]}
    target = datetime(2026, 6, 3, 9, 0, 0)
    assert service._reference_index(hourly, target) == 1


def test_reference_index_missing_hour_is_rejected(service):
    hourly = {"time": ["2026-06-03T08:00"]}
    target = datetime(2026, 6, 3, 9, 0, 0)

    with pytest.raises(WeatherDataError, match="Target hour 09:00"):
        service._reference_index(hourly, target)


def test_forecast_summary(service):
    hourly = {
        "time": ["2026-06-03T09:00"],
        "temperature_2m": [20],
        "apparent_temperature": [19],
        "precipitation_probability": [30],
        "precipitation": [0.5],
        "windspeed_10m": [12],
        "windgusts_10m": [20],
        "winddirection_10m": [180],
    }

    result = service._forecast_summary(hourly)

    assert result == [
        {
            "time": "09:00",
            "temp": 20,
            "app_temp": 19,
            "rain_prob": 30,
            "rain_mm": 0.5,
            "wind": 12,
            "gusts": 20,
            "wind_direction": 180,
            "weather_code": None,
            "condition": None,
        }
    ]


def test_forecast_summary_rejects_mismatched_series(service):
    hourly = {
        "time": ["2026-06-03T09:00", "2026-06-03T10:00"],
        "temperature_2m": [20],
        "apparent_temperature": [19],
        "precipitation_probability": [30],
        "precipitation": [0.5],
        "windspeed_10m": [12],
        "windgusts_10m": [20],
        "winddirection_10m": [180],
    }

    with pytest.raises(WeatherDataError, match="temperature_2m has 1 values"):
        service._forecast_summary(hourly)


def test_forecast_summary_uses_weather_code(service):
    hourly = {
        "time": ["2026-06-03T09:00"],
        "temperature_2m": [20],
        "apparent_temperature": [19],
        "precipitation_probability": [30],
        "precipitation": [0.5],
        "windspeed_10m": [12],
        "windgusts_10m": [20],
        "winddirection_10m": [180],
        "weathercode": [95],
    }

    result = service._forecast_summary(hourly)

    assert result[0]["weather_code"] == 95
    assert result[0]["condition"] == "Thunderstorm"


def test_coerce_float(service):
    assert service._coerce_float("12.5", 0.0) == 12.5
    assert service._coerce_float("bad", 1.0) == 1.0


def test_normalize_target_hour(service):
    assert service._normalize_target_hour(9) == 9
    assert service._normalize_target_hour("23") == 23
    for invalid in (-1, 24, "bad"):
        with pytest.raises(WeatherDataError):
            service._normalize_target_hour(invalid)


def test_get_weather_forecast_success(service, fixed_now):
    payload = {
        "hourly": {
            "time": ["2026-06-03T09:00", "2026-06-03T10:00"],
            "temperature_2m": [20, 22],
            "apparent_temperature": [19, 21],
            "precipitation_probability": [10, 20],
            "precipitation": [0.0, 0.2],
            "windspeed_10m": [12, 14],
            "windgusts_10m": [20, 25],
            "winddirection_10m": [180, 190],
            "weathercode": [1, 2],
        }
    }
    session = FakeSession(response=FakeResponse(payload=payload))
    service = WeatherService(
        config=WeatherConfig(),
        requests_session=session,
        timezone_finder=FakeTimezoneFinder("UTC"),
        now_func=fixed_now,
    )

    result = service.get_weather_forecast(45.0, 10.0, None, 9)

    assert result["status"] == "Success"
    assert result["metadata"]["local_timezone"] == "UTC"
    assert result["metadata"]["target_time_local"] == "09:00"
    assert result["metadata"]["analysis_scope"] == "full_day"
    assert result["reference_conditions"]["temp_actual"] == 20
    assert result["reference_conditions"]["temp_max"] == 22
    assert result["reference_conditions"]["weather_code"] == 1
    assert result["reference_conditions"]["condition"] == "Mainly clear"
    assert result["tactical_forecast"][0]["temp"] == 20
    assert result["tactical_forecast"][0]["condition"] == "Mainly clear"
    assert result["safety_advice"]["condition_at_peak_risk"] == "Partly cloudy"
    assert session.calls[0]["url"] == weather_module.OPEN_METEO_URL


def test_get_weather_forecast_passes_target_hour(service, fixed_now):
    payload = {
        "hourly": {
            "time": ["2026-06-03T14:00"],
            "temperature_2m": [25],
            "apparent_temperature": [24],
            "precipitation_probability": [5],
            "precipitation": [0.0],
            "windspeed_10m": [8],
            "windgusts_10m": [12],
            "winddirection_10m": [90],
            "weathercode": [0],
        }
    }
    session = FakeSession(response=FakeResponse(payload=payload))
    service = WeatherService(
        config=WeatherConfig(),
        requests_session=session,
        timezone_finder=FakeTimezoneFinder("UTC"),
        now_func=fixed_now,
    )

    result = service.get_weather_forecast(45.0, 10.0, None, 14)

    assert result["status"] == "Success"
    assert result["reference_conditions"]["reference_hour_local"] == "14:00"


def test_get_weather_forecast_safety_advice_scans_whole_window(service, fixed_now):
    payload = {
        "hourly": {
            "time": ["2026-06-03T09:00", "2026-06-03T10:00"],
            "temperature_2m": [15, 13],
            "apparent_temperature": [14, 9],
            "precipitation_probability": [80, 93],
            "precipitation": [0.4, 2.4],
            "windspeed_10m": [18.8, 26.6],
            "windgusts_10m": [62.3, 108.7],
            "winddirection_10m": [180, 190],
            "weathercode": [1, 2],
        }
    }
    session = FakeSession(response=FakeResponse(payload=payload))
    service = WeatherService(
        config=WeatherConfig(),
        requests_session=session,
        timezone_finder=FakeTimezoneFinder("UTC"),
        now_func=fixed_now,
    )

    result = service.get_weather_forecast(45.0, 10.0, None, 9)

    assert result["reference_conditions"]["wind_gusts"] == 62.3
    assert result["safety_advice"]["status"] == "NOT RECOMMENDED"
    assert result["safety_advice"]["wind_risk_score"] > 55


def test_get_weather_forecast_with_target_date(service, fixed_now):
    payload = {
        "hourly": {
            "time": ["2026-06-10T15:00"],
            "temperature_2m": [28],
            "apparent_temperature": [31],
            "precipitation_probability": [50],
            "precipitation": [3.0],
            "windspeed_10m": [30],
            "windgusts_10m": [40],
            "winddirection_10m": [200],
            "weathercode": [3],
        }
    }
    session = FakeSession(response=FakeResponse(payload=payload))
    service = WeatherService(
        config=WeatherConfig(),
        requests_session=session,
        timezone_finder=FakeTimezoneFinder("UTC"),
        now_func=fixed_now,
    )

    result = service.get_weather_forecast(45.0, 10.0, "2026-06-10", 15)

    assert result["status"] == "Success"
    assert result["metadata"]["date_analyzed"] == "2026-06-10"
    assert result["reference_conditions"]["reference_hour_local"] == "15:00"


def test_get_weather_forecast_no_hourly_data(service, fixed_now):
    session = FakeSession(response=FakeResponse(payload={}))
    service = WeatherService(
        config=WeatherConfig(),
        requests_session=session,
        timezone_finder=FakeTimezoneFinder("UTC"),
        now_func=fixed_now,
    )

    result = service.get_weather_forecast(45.0, 10.0, None, 9)

    assert result["status"] == "Error"
    assert "No hourly data returned from provider" in result["message"]


def test_get_weather_forecast_request_exception(service, fixed_now):
    session = FakeSession(exc=requests.exceptions.RequestException("network down"))
    service = WeatherService(
        config=WeatherConfig(),
        requests_session=session,
        timezone_finder=FakeTimezoneFinder("UTC"),
        now_func=fixed_now,
    )

    result = service.get_weather_forecast(45.0, 10.0, None, 9)

    assert result["status"] == "Error"
    assert "Weather API Connection Error: network down" == result["message"]


def test_get_weather_forecast_unexpected_exception(service, fixed_now):
    service = WeatherService(
        config=WeatherConfig(),
        requests_session=FakeSession(response=FakeResponse(payload={"hourly": None})),
        timezone_finder=FakeTimezoneFinder("UTC"),
        now_func=fixed_now,
    )

    result = service.get_weather_forecast(45.0, 10.0, None, 9)

    assert result["status"] == "Error"
    assert "Weather data validation error" in result["message"]


def test_get_weather_forecast_missing_reference_hour_is_error(service, fixed_now):
    payload = {
        "hourly": {
            "time": ["2026-06-03T08:00"],
            "temperature_2m": [20],
            "apparent_temperature": [19],
            "precipitation_probability": [10],
            "precipitation": [0.0],
            "windspeed_10m": [12],
            "windgusts_10m": [20],
            "winddirection_10m": [180],
            "weathercode": [1],
        }
    }
    session = FakeSession(response=FakeResponse(payload=payload))
    service = WeatherService(
        config=WeatherConfig(),
        requests_session=session,
        timezone_finder=FakeTimezoneFinder("UTC"),
        now_func=fixed_now,
    )

    result = service.get_weather_forecast(45.0, 10.0, None, 9)

    assert result["status"] == "Error"
    assert "Target hour 09:00 is not present" in result["message"]


def test_get_weather_forecast_rejects_invalid_coordinates(service, fixed_now):
    service = WeatherService(
        config=WeatherConfig(),
        requests_session=FakeSession(response=FakeResponse(payload={})),
        timezone_finder=FakeTimezoneFinder("UTC"),
        now_func=fixed_now,
    )

    result = service.get_weather_forecast(95.0, 10.0, None, 9)

    assert result["status"] == "Error"
    assert "latitude must be between" in result["message"]


def test_get_weather_forecast_empty_temperature_max(service, fixed_now):
    payload = {
        "hourly": {
            "time": ["2026-06-03T09:00"],
            "temperature_2m": [],
            "apparent_temperature": [19],
            "precipitation_probability": [10],
            "precipitation": [0.0],
            "windspeed_10m": [12],
            "windgusts_10m": [20],
            "winddirection_10m": [180],
            "weathercode": [1],
        }
    }
    session = FakeSession(response=FakeResponse(payload=payload))
    service = WeatherService(
        config=WeatherConfig(),
        requests_session=session,
        timezone_finder=FakeTimezoneFinder("UTC"),
        now_func=fixed_now,
    )

    result = service.get_weather_forecast(45.0, 10.0, None, 9)

    assert result["status"] == "Error"
    assert "temperature_2m" in result["message"]


def test_apply_weather_windowing_updates_reference_conditions():
    weather_data = {
        "tactical_forecast": [
            {"time": "08:00", "temp": "18", "wind": "10", "wind_direction": "180"},
            {"time": "09:00", "temp": "20", "wind": "12", "wind_direction": "190"},
            {"time": "10:00", "temp": "22", "wind": "14", "wind_direction": "200"},
        ],
        "reference_conditions": {},
    }

    result = apply_weather_windowing(weather_data, 9, 10)

    assert len(result["tactical_forecast"]) == 2
    assert result["reference_conditions"]["temp"] == 21.0
    assert result["reference_conditions"]["wind_speed"] == 13.0
    assert result["reference_conditions"]["wind_dir_degrees"] == 195
    assert result["reference_conditions"]["wind_direction_ambiguous"] is False
    assert result["reference_conditions"]["reference_hour"] == "Calculated window 09-10"


def test_apply_weather_windowing_recomputes_safety_advice_for_ride_window():
    weather_data = {
        "tactical_forecast": [
            {
                "time": "08:00",
                "app_temp": "18",
                "rain_prob": "10",
                "rain_mm": "0.0",
                "wind": "60",
                "gusts": "120",
                "wind_direction": "180",
            },
            {
                "time": "09:00",
                "app_temp": "19",
                "rain_prob": "10",
                "rain_mm": "0.0",
                "wind": "12",
                "gusts": "20",
                "wind_direction": "190",
            },
            {
                "time": "20:00",
                "app_temp": "18",
                "rain_prob": "10",
                "rain_mm": "0.0",
                "wind": "60",
                "gusts": "120",
                "wind_direction": "180",
            },
        ],
        "reference_conditions": {},
        "safety_advice": {"status": "NOT RECOMMENDED"},
    }

    result = apply_weather_windowing(weather_data, 9, 19)

    assert result["safety_advice"]["status"] == "CLEAR"
    assert result["safety_advice"]["wind_risk_score"] == round((12 * 0.4) + (20 * 0.6), 1)


def test_apply_weather_windowing_creates_reference_conditions_if_missing():
    weather_data = {
        "tactical_forecast": [
            {"time": "09:00", "temp": "20", "wind": "12", "wind_direction": "190"},
        ]
    }

    result = apply_weather_windowing(weather_data, 9, 9)

    assert "reference_conditions" in result
    assert result["reference_conditions"]["temp"] == 20.0


def test_apply_weather_windowing_empty_window_returns_unavailable():
    weather_data = {
        "tactical_forecast": [
            {"time": "08:00", "temp": "18", "wind": "10", "wind_direction": "180"},
        ],
        "reference_conditions": {},
    }

    result = apply_weather_windowing(weather_data, 9, 10)

    assert result["tactical_forecast"] == []
    assert result["safety_advice"]["status"] == "UNAVAILABLE"


def test_apply_weather_windowing_skips_bad_rows():
    weather_data = {
        "tactical_forecast": [
            {"time": "bad", "temp": "20", "wind": "12", "wind_direction": "190"},
            {"time": "09:00", "temp": "bad", "wind": "12", "wind_direction": "190"},
            {"time": "10:00", "temp": "22", "wind": "14", "wind_direction": "200"},
            {"temp": "22", "wind": "14", "wind_direction": "200"},
        ],
        "reference_conditions": {},
    }

    result = apply_weather_windowing(weather_data, 9, 10)

    assert len(result["tactical_forecast"]) == 2
    assert result["reference_conditions"]["temp"] == 22.0


def test_apply_weather_windowing_separates_day_and_window_extremes():
    weather_data = {
        "tactical_forecast": [
            {
                "time": "09:00",
                "temp": "20",
                "wind": "10",
                "wind_direction": "180",
                "rain_mm": "0.5",
            },
            {
                "time": "10:00",
                "temp": "22",
                "wind": "12",
                "wind_direction": "190",
                "rain_mm": "1.5",
            },
            {
                "time": "18:00",
                "temp": "35",
                "wind": "14",
                "wind_direction": "200",
                "rain_mm": "0.0",
            },
        ],
        "reference_conditions": {"temp_max": 35},
    }

    result = apply_weather_windowing(weather_data, 9, 10)
    ref = result["reference_conditions"]

    assert ref["day_temp_max"] == 35
    assert ref["temp_max"] == 22.0
    assert ref["window_temp_max"] == 22.0
    assert ref["window_temp_min"] == 20.0
    assert ref["window_rain_total_mm"] == 2.0
    assert ref["temperature_basis"] == "ride_window"
    assert result["metadata"]["weather_window"] == {"start": 9, "end": 10}


def test_apply_weather_windowing_rejects_invalid_boundaries():
    with pytest.raises(WeatherDataError, match="start must be between"):
        apply_weather_windowing({"tactical_forecast": []}, 24, 25)
    with pytest.raises(WeatherDataError, match="end hour must not precede"):
        apply_weather_windowing({"tactical_forecast": []}, 12, 9)


def test_ride_window_temperature_ignores_daily_peak():
    weather_data = {
        "metadata": {"target_time_local": "08:00"},
        "tactical_forecast": [
            {"time": "08:00", "temp": "18"},
            {"time": "09:00", "temp": "20"},
            {"time": "10:00", "temp": "22"},
            {"time": "11:00", "temp": "35"},
        ],
        "reference_conditions": {"temp_max": 35},
    }

    assert ride_window_temperature(weather_data, 2.5) == (22.0, "ride_window")
    assert ride_window_temperature(weather_data, 8.0, start_hour=11, end_hour=11) == (
        35.0,
        "ride_window",
    )


def test_circular_mean_degrees_handles_wraparound_and_ambiguity():
    mean, ambiguous = WeatherService._circular_mean_degrees([359.0, 1.0])
    assert mean == 0
    assert ambiguous is False

    mean, ambiguous = WeatherService._circular_mean_degrees([0.0, 180.0])
    assert mean is None
    assert ambiguous is True


def test_module_level_wrapper(monkeypatch):
    class FakeService:
        def __init__(self):
            self.calls = []

        def get_weather_forecast(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "status": "Success",
                "metadata": {},
                "tactical_forecast": [],
                "reference_conditions": {},
                "safety_advice": {},
            }

    fake_service = FakeService()
    monkeypatch.setattr(weather_module, "service", fake_service)

    result = get_weather_forecast(45.0, 10.0, None, 9)

    assert result["status"] == "Success"
    assert len(fake_service.calls) == 1
