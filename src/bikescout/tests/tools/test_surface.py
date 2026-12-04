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

from types import SimpleNamespace

import pytest

import bikescout.tools.surface as surface_module
from bikescout.schemas import TireSetupRecommendation
from bikescout.tools.surface import (
    SurfaceAnalyzerConfig,
    SurfaceAnalyzerService,
    _extract_dominant_surface,
    _normalize_mud_index,
    get_surface_analyzer,
)


def sample_tire_setup(**overrides):
    defaults = {
        "wheel_label": "700c",
        "tire_width_mm": 40,
        "rim_internal_width_mm": 21,
        "casing_type": "xc",
        "tubeless": True,
        "psi_front": 32.9,
        "psi_rear": 37.1,
        "bar_front": 2.27,
        "bar_rear": 2.56,
        "strategy": "Standard",
        "load_split": {"front": 0.45, "rear": 0.55},
        "knob_choice": "All-Terrain / Trail",
        "tactical_display": "700c wheels | F: 32.9 PSI | R: 37.1 PSI [Standard Setup]",
    }
    defaults.update(overrides)
    return TireSetupRecommendation(**defaults)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self.payload = payload if payload is not None else {}
        self.text = text

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, responses=None):
        self.responses = responses or []
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(
            {
                "url": url,
                "json": json,
                "headers": headers,
                "timeout": timeout,
            }
        )
        if not self.responses:
            raise RuntimeError("No fake responses available")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture
def rider():
    return SimpleNamespace(weight_kg=78.0, fitness_level="medium")


@pytest.fixture
def bike():
    return SimpleNamespace(
        bike_type="gravel",
        tire_size="700c",
        tire_width_mm=40,
        battery_wh=0,
    )


@pytest.fixture
def mission():
    return SimpleNamespace(
        total_length_km=25.0,
        profile="cycling-regular",
        complexity=10,
        seed=42,
        surface_preference=None,
        assist_mode="Trail",
    )


def test_extract_dominant_surface_missing_returns_unknown():
    assert _extract_dominant_surface(None, {}) == "Unknown"
    assert _extract_dominant_surface({}, {}) == "Unknown"


def test_extract_dominant_surface_success():
    surface_extra = {
        "summary": [
            {"value": 1, "distance": 1000},
            {"value": 5, "distance": 2000},
        ]
    }
    surface_map = {1: "Asphalt", 5: "Gravel"}
    assert _extract_dominant_surface(surface_extra, surface_map) == "Gravel"


def test_normalize_mud_index_maps_tael_mm_to_zero_one():
    assert _normalize_mud_index(0.0) == 0.0
    assert _normalize_mud_index(10.0) == 0.5
    assert _normalize_mud_index(20.0) == 1.0
    assert _normalize_mud_index(35.0) == 1.0
    assert _normalize_mud_index("bad") == 0.0


def test_surface_analyzer_passes_physical_setup_inputs_and_normalized_mud(rider, bike, mission):
    calls = {}
    service = SurfaceAnalyzerService(
        config=SurfaceAnalyzerConfig(),
        http_session=FakeSession(
            responses=[
                FakeResponse(
                    status_code=200,
                    payload={
                        "features": [
                            {
                                "properties": {
                                    "extras": {
                                        "surface": {
                                            "summary": [
                                                {"value": 5, "distance": 2000},
                                            ]
                                        }
                                    }
                                },
                                "geometry": {
                                    "coordinates": [
                                        [10.0, 45.0, 100],
                                        [10.001, 45.0, 101],
                                        [10.002, 45.0, 102],
                                    ]
                                },
                            }
                        ]
                    },
                )
            ]
        ),
        mud_analyzer=lambda *args, **kwargs: {
            "metadata": {},
            "tactical_analysis": {"mud_risk_numeric": 12.0},
        },
        compatibility_analyzer=lambda *args, **kwargs: ([], [], True),
        tire_setup_getter=lambda **kwargs: calls.update(kwargs) or sample_tire_setup(),
        battery_drain_calculator=lambda **kwargs: {},
    )
    bike.rim_internal_width_mm = 19
    bike.casing_type = "enduro"
    bike.tubeless = False

    result = service.get_surface_analyzer("key", 45.0, 10.0, rider, bike, mission)

    assert result["status"] == "Success"
    assert calls["mud_index"] == 0.6
    assert calls["tire_width_mm"] == 40
    assert calls["rim_internal_width_mm"] == 19
    assert calls["casing_type"] == "enduro"
    assert calls["tubeless"] is False
    assert calls["ascent_m"] >= 0.0
    assert calls["surface_analysis"] == []


@pytest.fixture
def service():
    return SurfaceAnalyzerService(
        config=SurfaceAnalyzerConfig(),
        http_session=FakeSession(),
        mud_analyzer=lambda lat, lon, surface, target_date: {
            "metadata": {"target_date": "2026-06-03T00:00:00+00:00"},
            "tactical_analysis": {
                "mud_risk_numeric": 3.5,
                "mud_risk_score": "Medium",
                "traction_risk": {"level": "Medium"},
                "trail_damage_risk": {"level": "Low"},
                "dry_time_eta": "8 hours",
            },
        },
        compatibility_analyzer=lambda bike_type, tire_width_mm, extras, surface_map, rim_internal_width_mm=None: (
            [{"type": "Gravel", "percentage": "70%"}, {"type": "Asphalt", "percentage": "30%"}],
            ["Caution"],
            True,
        ),
        tire_setup_getter=lambda **kwargs: sample_tire_setup(),
        battery_drain_calculator=lambda **kwargs: {"status": "Success", "battery_metrics": {}},
    )


def test_safe_complexity(service):
    assert service._safe_complexity(1) == 3
    assert service._safe_complexity(50) == 30
    assert service._safe_complexity("bad") == 10


def test_safe_length_m(service):
    assert service._safe_length_m(12.5) == 12500
    assert service._safe_length_m("bad") == 0


def test_attempts_for_profile(service):
    assert service._attempts_for_profile("cycling-electric")[0][0] == "cycling-mountain"
    assert service._attempts_for_profile("cycling-mountain")[0][0] == "cycling-mountain"
    assert service._attempts_for_profile("cycling-road")[0][0] == "cycling-road"
    assert service._attempts_for_profile("other")[0][0] == "cycling-regular"


def test_request_body_avoid_unpaved(service, mission):
    mission.surface_preference = "avoid_unpaved"
    body = service._request_body(45.0, 10.0, mission, 10000, 8, ["surface"])

    assert body["coordinates"] == [[10.0, 45.0]]
    assert body["extra_info"] == ["surface"]
    assert body["options"]["avoid_features"] == ["ferries", "unpaved"]


def test_request_body_always_avoids_ferries(service, mission):
    mission.surface_preference = None
    body = service._request_body(45.0, 10.0, mission, 10000, 8, ["surface"])

    assert body["options"]["avoid_features"] == ["ferries"]


def test_request_body_prefer_paved(service, mission):
    mission.surface_preference = "prefer_paved"
    body = service._request_body(45.0, 10.0, mission, 10000, 8, ["surface"])

    assert body["options"]["avoid_polygons"] == {}
    assert body["options"]["avoid_features"] == ["ferries", "unpaved"]


def test_geometry_distance_m(service):
    geometry = [
        [10.0, 45.0, 100],
        [10.001, 45.001, 101],
        [10.002, 45.002, 102],
    ]
    assert service._geometry_distance_m(geometry) > 0


def test_flat_surface_breakdown(service):
    breakdown = [{"type": "gravel", "percentage": "70%"}, {"type": "asphalt", "percentage": "30%"}]
    assert service._flat_surface_breakdown(breakdown) == {"Gravel": 70, "Asphalt": 30}


def test_flat_surface_breakdown_invalid(service):
    assert service._flat_surface_breakdown("bad") == {}
    assert service._flat_surface_breakdown([{"type": "gravel", "percentage": None}]) == {}


def test_emtb_analysis_non_emtb(service, bike, rider, mission):
    result = service._emtb_analysis(bike, rider, mission, 500, 20000, [], 2.0)
    assert result is None


def test_emtb_analysis_success(service, rider, mission):
    bike = SimpleNamespace(
        bike_type="E-MTB",
        battery_wh=625,
    )
    result = service._emtb_analysis(
        bike=bike,
        rider=rider,
        mission=mission,
        clean_ascent=500,
        real_dist_m=20000,
        breakdown=[{"type": "gravel", "percentage": "70%"}],
        mud_score_val=2.0,
    )
    assert result == {"status": "Success", "battery_metrics": {}}


def test_emtb_analysis_battery_failure(rider, mission):
    service = SurfaceAnalyzerService(
        config=SurfaceAnalyzerConfig(),
        http_session=FakeSession(),
        mud_analyzer=lambda *args, **kwargs: {},
        compatibility_analyzer=lambda *args, **kwargs: ([], [], True),
        tire_setup_getter=lambda **kwargs: sample_tire_setup(),
        battery_drain_calculator=lambda **kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    bike = SimpleNamespace(
        bike_type="E-MTB",
        battery_wh=625,
    )

    result = service._emtb_analysis(
        bike=bike,
        rider=rider,
        mission=mission,
        clean_ascent=500,
        real_dist_m=20000,
        breakdown=[],
        mud_score_val=2.0,
    )
    assert result == {"error": "Battery calculation failed"}


def test_get_surface_analyzer_success(service, rider, bike, mission):
    payload = {
        "features": [
            {
                "properties": {
                    "extras": {
                        "surface": {
                            "summary": [
                                {"value": 5, "distance": 2000},
                                {"value": 1, "distance": 1000},
                            ]
                        },
                        "waytype": {},
                    }
                },
                "geometry": {
                    "coordinates": [
                        [10.0, 45.0, 100],
                        [10.001, 45.001, 102],
                        [10.002, 45.002, 105],
                        [10.003, 45.003, 103],
                        [10.004, 45.004, 108],
                        [10.005, 45.005, 110],
                        [10.006, 45.006, 115],
                        [10.007, 45.007, 111],
                    ]
                },
            }
        ]
    }

    service.http_session = FakeSession(responses=[FakeResponse(status_code=200, payload=payload)])

    result = service.get_surface_analyzer("key", 45.0, 10.0, rider, bike, mission)

    assert result["status"] == "Success"
    assert result["profile_used"] == "cycling-regular"
    assert result["metadata"]["api_extras"] == ["surface", "waytype"]
    assert result["metadata"]["elevation_source"].startswith("ORS geometry")
    assert result["mechanical_setup"]["compatible"] is True
    assert result["emtb_tactical"] is None

    terrain = result["tactical_briefing"]["terrain_analysis"]
    assert terrain["profile_points"] == 8
    assert terrain["total_ascent_m"] > 0
    assert terrain["max_gradient"] > 0
    assert result["tactical_briefing"]["elevation_gain_m"] == round(terrain["total_ascent_m"])


def test_get_surface_analyzer_success_with_emtb(service, rider, mission):
    bike = SimpleNamespace(
        bike_type="E-MTB",
        tire_size="29",
        tire_width_mm=60,
        battery_wh=625,
    )
    payload = {
        "features": [
            {
                "properties": {
                    "extras": {"surface": {"summary": [{"value": 5, "distance": 1000}]}}
                },
                "geometry": {
                    "coordinates": [
                        [10.0, 45.0, 100],
                        [10.001, 45.001, 102],
                        [10.002, 45.002, 105],
                        [10.003, 45.003, 103],
                        [10.004, 45.004, 108],
                        [10.005, 45.005, 110],
                        [10.006, 45.006, 115],
                        [10.007, 45.007, 111],
                    ]
                },
            }
        ]
    }
    service.http_session = FakeSession(responses=[FakeResponse(status_code=200, payload=payload)])

    result = service.get_surface_analyzer("key", 45.0, 10.0, rider, bike, mission)

    assert result["status"] == "Success"
    assert result["emtb_tactical"] == {"status": "Success", "battery_metrics": {}}


def test_get_surface_analyzer_fallback_after_ors_error(service, rider, bike, mission):
    mission.profile = "cycling-mountain"
    service.http_session = FakeSession(
        responses=[
            FakeResponse(
                status_code=400, payload={"error": {"message": "bad request"}}, text="bad request"
            ),
            FakeResponse(
                status_code=200,
                payload={
                    "features": [
                        {
                            "properties": {
                                "extras": {"surface": {"summary": [{"value": 1, "distance": 1000}]}}
                            },
                            "geometry": {
                                "coordinates": [
                                    [10.0, 45.0, 100],
                                    [10.001, 45.001, 101],
                                    [10.002, 45.002, 102],
                                    [10.003, 45.003, 103],
                                    [10.004, 45.004, 104],
                                    [10.005, 45.005, 105],
                                    [10.006, 45.006, 106],
                                    [10.007, 45.007, 107],
                                ]
                            },
                        }
                    ]
                },
            ),
        ]
    )

    result = service.get_surface_analyzer("key", 45.0, 10.0, rider, bike, mission)

    assert result["status"] == "Success"
    assert result["profile_used"] == "cycling-regular"


def test_get_surface_analyzer_returns_global_failure_after_all_attempts(
    service, rider, bike, mission
):
    service.http_session = FakeSession(
        responses=[
            FakeResponse(status_code=400, payload={"error": {"message": "bad1"}}, text="bad1"),
            FakeResponse(status_code=500, payload={}, text="bad2"),
        ]
    )

    result = service.get_surface_analyzer("key", 45.0, 10.0, rider, bike, mission)

    assert result["status"] == "Error"
    assert "Global failure:" in result["message"]


def test_get_surface_analyzer_handles_local_processing_error(service, rider, bike, mission):
    service.http_session = FakeSession(
        responses=[
            FakeResponse(status_code=200, payload={"features": []}),
            FakeResponse(status_code=200, payload={"features": []}),
        ]
    )

    result = service.get_surface_analyzer("key", 45.0, 10.0, rider, bike, mission)

    assert result["status"] == "Error"
    assert "Global failure: Local processing error:" in result["message"]


def test_get_surface_analyzer_uses_provided_route_feature_without_ors_request(
    service, rider, bike, mission
):
    geometry = [
        [10.0, 45.0, 100],
        [10.001, 45.001, 102],
        [10.002, 45.002, 105],
        [10.003, 45.003, 103],
        [10.004, 45.004, 108],
        [10.005, 45.005, 110],
        [10.006, 45.006, 115],
        [10.007, 45.007, 111],
    ]
    route_feature = {
        "properties": {"extras": {"surface": {"summary": [{"value": 5, "distance": 2000}]}}},
        "geometry": {"coordinates": geometry},
    }
    service.http_session = FakeSession(responses=[])

    result = service.get_surface_analyzer(
        "key", 45.0, 10.0, rider, bike, mission, route_feature=route_feature
    )

    assert result["status"] == "Success"
    assert result["profile_used"] == "cycling-regular"
    assert service.http_session.calls == []
    terrain = result["tactical_briefing"]["terrain_analysis"]
    assert terrain["profile_points"] == len(geometry)
    assert result["tactical_briefing"]["distance_km"] == round(
        terrain["profile_length_m"] / 1000, 2
    )
    assert result["tactical_briefing"]["elevation_gain_m"] == round(terrain["total_ascent_m"])


def test_get_surface_analyzer_provided_route_error_is_structured(service, rider, bike, mission):
    service.http_session = FakeSession(responses=[])

    result = service.get_surface_analyzer(
        "key", 45.0, 10.0, rider, bike, mission, route_feature="invalid"
    )

    assert result["status"] == "Error"
    assert "Local processing error" in result["message"]
    assert service.http_session.calls == []


def test_module_level_wrapper(monkeypatch, rider, bike, mission):
    class FakeService:
        def __init__(self):
            self.calls = []

        def get_surface_analyzer(self, **kwargs):
            self.calls.append(kwargs)
            return {"status": "Success"}

    fake_service = FakeService()
    monkeypatch.setattr(surface_module, "service", fake_service)

    result = get_surface_analyzer("key", 45.0, 10.0, rider, bike, mission)

    assert result == {"status": "Success"}
    assert len(fake_service.calls) == 1


def test_directions_endpoint_uses_heigit_host():
    assert surface_module.ORS_DIRECTIONS_URL == (
        "https://api.heigit.org/openrouteservice/v2/directions"
    )
