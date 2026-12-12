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

import base64
import json
import os
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

import bikescout.mcp_server as mcp_server
from bikescout import auth, ride_log, user_knowledge

TEST_USERNAME = "tester"
TEST_PASSWORD = "password123"


def _new_app() -> AppTest:
    """Return an AppTest instance already signed in with a local test account."""
    user = auth.authenticate(TEST_USERNAME, TEST_PASSWORD)
    if user is None:
        user = auth.create_user(TEST_USERNAME, TEST_PASSWORD)
    at = AppTest.from_file(str(APP_PATH))
    at.session_state["auth_user"] = user
    return at


class SpyTrace:
    """Records observability calls without contacting Langfuse."""

    def __init__(self) -> None:
        self.normalizations: list[tuple[dict, dict]] = []
        self.decisions: list[dict] = []
        self.tool_calls: list[dict] = []
        self.output: object = None

    @contextmanager
    def llm_generation(self, **kwargs):
        yield SimpleNamespace(output=None, usage=None)

    @contextmanager
    def tool_call(self, **kwargs):
        record = SimpleNamespace(output=None)
        self.tool_calls.append(kwargs)
        yield record

    def record_normalization(self, raw_args, effective_args) -> None:
        self.normalizations.append((dict(raw_args), dict(effective_args)))

    def record_decision(self, *, warnings, gonogo, gonogo_error) -> None:
        self.decisions.append(
            {"warnings": warnings, "gonogo": gonogo, "gonogo_error": gonogo_error}
        )

    def set_output(self, output) -> None:
        self.output = output


APP_PATH = Path(__file__).resolve().parent.parent / "app.py"
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="
)


class TestAppScript:
    @pytest.fixture
    def app_test(self, tmp_path, monkeypatch):
        # The repo ships a real GGUF model in models/; running the app with a
        # CWD without it makes the app skip loading the local LLM, keeping the
        # AppTest run fast and offline.
        monkeypatch.chdir(tmp_path)
        return _new_app().run()

    def test_app_renders_plan_tab_by_default(self, app_test):
        assert not app_test.exception
        assert app_test.radio(key="workspace_tab_selector").value == "Plan a Ride"
        assert any("Guided ride planning" in m.value for m in app_test.markdown)

    def test_requires_sign_in_before_workspace(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        at = AppTest.from_file(str(APP_PATH)).run()

        assert not at.exception
        assert any(tab.label == "Sign in" for tab in at.tabs)
        assert not at.radio

    def test_sign_in_unlocks_workspace(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        auth.create_user("rider", "password123")

        at = AppTest.from_file(str(APP_PATH)).run()
        at.text_input(key="auth_sign_in_username").set_value("rider")
        at.text_input(key="auth_sign_in_password").set_value("password123")
        next(b for b in at.form_submit_button if b.label == "Sign in").click().run()

        assert not at.exception
        assert at.session_state["auth_user"]["username"] == "rider"
        assert at.radio(key="workspace_tab_selector").value == "Plan a Ride"

    def test_create_account_unlocks_workspace(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        at = AppTest.from_file(str(APP_PATH)).run()

        at.text_input(key="auth_create_username").set_value("newrider")
        at.text_input(key="auth_create_password").set_value("password123")
        at.text_input(key="auth_create_confirm").set_value("password123")
        next(b for b in at.form_submit_button if b.label == "Create account").click().run()

        assert not at.exception
        assert at.session_state["auth_user"]["username"] == "newrider"
        assert at.radio(key="workspace_tab_selector").value == "Plan a Ride"

    def test_sign_out_returns_to_auth_screen(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        at = _new_app().run()

        at.button(key="auth_sign_out").click().run()

        assert not at.exception
        assert at.session_state["auth_user"] is None
        assert any(tab.label == "Sign in" for tab in at.tabs)
        assert not at.radio

    def test_rider_knowledge_panel_shows_learned_values(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        at = _new_app()
        user_id = int(at.session_state["auth_user"]["id"])
        for distance_fit in ("right", "too_long"):
            ride_id = ride_log.save_ride(
                user_id=user_id,
                prompt="Knowledge ride",
                briefing="Briefing",
                result={"status": "Success", "info": {"distance_km": 30.0}},
            )
            ride_log.save_feedback(
                ride_id,
                user_id=user_id,
                route_fit="matched",
                conditions="as_forecast",
                fueling="right",
                distance_fit=distance_fit,
                rating=4,
            )

        at.run()

        assert not at.exception
        assert any("Distance tolerance" in m.value for m in at.markdown)
        assert any("1 of 2 recent rides matched" in c.value for c in at.caption)

    def test_rider_knowledge_panel_switches_single_value_off(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        at = _new_app()
        user_id = int(at.session_state["auth_user"]["id"])
        for distance_fit in ("right", "too_long"):
            ride_id = ride_log.save_ride(
                user_id=user_id,
                prompt="Knowledge ride",
                briefing="Briefing",
                result={"status": "Success", "info": {"distance_km": 30.0}},
            )
            ride_log.save_feedback(
                ride_id,
                user_id=user_id,
                route_fit="matched",
                conditions="as_forecast",
                fueling="right",
                distance_fit=distance_fit,
                rating=4,
            )

        at.run()
        toggle_key = f"knowledge_key_toggle_{user_id}_distance_flex_percent"
        assert at.toggle(key=toggle_key).value is True

        at.toggle(key=toggle_key).set_value(False).run()

        assert not at.exception
        stored = auth.get_user(user_id)
        assert stored is not None
        assert stored["knowledge_disabled_keys"] == ["distance_flex_percent"]
        knowledge = user_knowledge.compute_user_knowledge(user_id)
        assert knowledge.key_enabled("distance_flex_percent") is False
        assert knowledge.active_value("distance_flex_percent") is None
        assert knowledge.value("distance_flex_percent") == 10

    def test_rider_knowledge_reset_clears_learned_values(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        at = _new_app()
        user_id = int(at.session_state["auth_user"]["id"])
        for _ in range(2):
            ride_id = ride_log.save_ride(
                user_id=user_id,
                prompt="Knowledge ride",
                briefing="Briefing",
                result={"status": "Success", "info": {"distance_km": 30.0}},
            )
            ride_log.save_feedback(
                ride_id,
                user_id=user_id,
                route_fit="matched",
                conditions="as_forecast",
                fueling="right",
                distance_fit="too_long",
                rating=4,
            )

        at.run()
        at.button(key=f"knowledge_reset_{user_id}").click().run()

        assert not at.exception
        assert any("Add post-ride feedback" in i.value for i in at.info)

    def test_chat_planner_tab_shows_empty_state(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        at = _new_app()
        at.session_state["workspace_tab_selector"] = "Chat Planner"
        at.run()
        assert not at.exception
        assert at.radio(key="workspace_tab_selector").value == "Chat Planner"
        assert any("Start a mission" in m.value for m in at.markdown)

    def test_gpx_tab_renders(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        at = _new_app()
        at.session_state["workspace_tab_selector"] = "GPX Audit"
        at.run()
        assert not at.exception
        assert any("GPX tactical audit" in m.value for m in at.markdown)

    def test_ride_log_tab_shows_empty_state(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        at = _new_app()
        at.session_state["workspace_tab_selector"] = "Ride Log"
        at.run()
        assert not at.exception
        assert any("No planned rides yet" in m.value for m in at.markdown)

    def test_ride_log_tab_renders_saved_ride_and_feedback_form(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        ride_id = ride_log.save_ride(
            user_id=1,
            prompt="30 km MTB loop near Trento",
            briefing="Mission briefing",
            result={
                "status": "Success",
                "info": {
                    "route_type": "Round Trip",
                    "distance_km": 30.0,
                    "ascent_m": 620,
                    "difficulty": "Moderate",
                },
                "warnings": [],
            },
            location_name="Trento",
            bike_type="mtb",
            route_mode="loop",
            verdict="GO",
            trace_id="trace-ride",
        )

        at = _new_app()
        at.session_state["workspace_tab_selector"] = "Ride Log"
        at.run()

        assert not at.exception
        selected_label = at.selectbox(key="ride_log_selector").value
        assert selected_label is not None
        assert selected_label.startswith(f"#{ride_id}")
        assert any("Trento" in m.value for m in at.markdown)
        assert at.segmented_control(key=f"ride_feedback_route_fit_{ride_id}")
        assert at.segmented_control(key=f"ride_feedback_effort_{ride_id}")
        assert at.segmented_control(key=f"ride_feedback_distance_{ride_id}")
        assert at.feedback(key=f"ride_feedback_rating_{ride_id}")

        at.segmented_control(key=f"ride_feedback_route_fit_{ride_id}").set_value("matched")
        at.segmented_control(key=f"ride_feedback_effort_{ride_id}").set_value("right")
        at.segmented_control(key=f"ride_feedback_distance_{ride_id}").set_value("right")
        at.segmented_control(key=f"ride_feedback_conditions_{ride_id}").set_value("as_forecast")
        at.segmented_control(key=f"ride_feedback_fueling_{ride_id}").set_value("right")
        at.feedback(key=f"ride_feedback_rating_{ride_id}").set_value(4)
        at.text_area(key=f"ride_feedback_note_{ride_id}").set_value("Great ride.")
        at.form_submit_button[0].click().run()

        assert not at.exception
        feedback = ride_log.get_feedback(ride_id, user_id=1)
        assert feedback is not None
        assert feedback["verdict_accuracy"] == pytest.approx(1.0)
        assert feedback["rating"] == 5
        assert feedback["note"] == "Great ride."
        assert feedback["effort"] == "right"
        assert feedback["distance_fit"] == "right"
        assert feedback["scores_synced"] == 0
        assert any("Feedback saved locally" in message.value for message in at.success)

    def test_ride_log_battery_feedback_for_e_bike(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        ride_id = ride_log.save_ride(
            user_id=1,
            prompt="30 km e-MTB loop near Trento",
            briefing="Mission briefing",
            result={"status": "Success", "info": {"distance_km": 30.0}},
            location_name="Trento",
            bike_type="e-mtb",
        )

        at = _new_app()
        at.session_state["workspace_tab_selector"] = "Ride Log"
        at.run()

        assert not at.exception
        assert at.segmented_control(key=f"ride_feedback_battery_{ride_id}")

        at.segmented_control(key=f"ride_feedback_route_fit_{ride_id}").set_value("matched")
        at.segmented_control(key=f"ride_feedback_effort_{ride_id}").set_value("right")
        at.segmented_control(key=f"ride_feedback_distance_{ride_id}").set_value("right")
        at.segmented_control(key=f"ride_feedback_conditions_{ride_id}").set_value("as_forecast")
        at.segmented_control(key=f"ride_feedback_fueling_{ride_id}").set_value("right")
        at.segmented_control(key=f"ride_feedback_battery_{ride_id}").set_value("more")
        at.feedback(key=f"ride_feedback_rating_{ride_id}").set_value(4)
        at.form_submit_button[0].click().run()

        assert not at.exception
        feedback = ride_log.get_feedback(ride_id, user_id=1)
        assert feedback is not None
        assert feedback["battery_fit"] == "more"

    def test_ride_log_mud_actual_feedback_for_mtb(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        ride_id = ride_log.save_ride(
            user_id=1,
            prompt="30 km MTB loop near Finale",
            briefing="Mission briefing",
            result={"status": "Success", "info": {"distance_km": 30.0}},
            location_name="Finale Ligure",
            bike_type="mtb",
        )

        at = _new_app()
        at.session_state["workspace_tab_selector"] = "Ride Log"
        at.run()

        assert not at.exception
        assert at.segmented_control(key=f"ride_feedback_mud_actual_{ride_id}")

        at.segmented_control(key=f"ride_feedback_route_fit_{ride_id}").set_value("matched")
        at.segmented_control(key=f"ride_feedback_effort_{ride_id}").set_value("right")
        at.segmented_control(key=f"ride_feedback_distance_{ride_id}").set_value("right")
        at.segmented_control(key=f"ride_feedback_conditions_{ride_id}").set_value("off")
        at.segmented_control(key=f"ride_feedback_fueling_{ride_id}").set_value("right")
        at.segmented_control(key=f"ride_feedback_mud_actual_{ride_id}").set_value("very_muddy")
        at.feedback(key=f"ride_feedback_rating_{ride_id}").set_value(3)
        at.form_submit_button[0].click().run()

        assert not at.exception
        feedback = ride_log.get_feedback(ride_id, user_id=1)
        assert feedback is not None
        assert feedback["mud_actual"] == "very_muddy"

    def test_ride_log_tab_deletes_selected_ride(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        ride_id = ride_log.save_ride(
            user_id=1,
            prompt="30 km MTB loop near Trento",
            briefing="Mission briefing",
            result={"status": "Success", "info": {"distance_km": 30.0}},
            location_name="Trento",
            bike_type="mtb",
        )

        at = _new_app()
        at.session_state["workspace_tab_selector"] = "Ride Log"
        at.run()

        assert not at.exception
        at.button(key=f"ride_log_delete_{ride_id}").click().run()

        assert not at.exception
        assert ride_log.get_ride(ride_id, user_id=1) is None
        assert any("No planned rides yet" in m.value for m in at.markdown)
        assert any("Ride deleted" in message.value for message in at.success)

    def test_missing_ors_key_disables_chat_and_actions(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("ORS_API_KEY", raising=False)
        monkeypatch.setattr(mcp_server, "ORS_API_KEY", None)
        at = _new_app().run()

        assert not at.exception
        assert any("OpenRouteService key is not set" in w.value for w in at.warning)
        assert at.form_submit_button[0].disabled

        at.session_state["workspace_tab_selector"] = "Chat Planner"
        at.run()
        assert not at.exception
        assert any("OpenRouteService key is not set" in w.value for w in at.warning)
        assert at.chat_input[0].disabled
        example_button = next(b for b in at.button if b.key == "use_chat_example")
        assert example_button.disabled

        at.session_state["workspace_tab_selector"] = "GPX Audit"
        at.run()
        assert not at.exception
        assert any("OpenRouteService key is not set" in w.value for w in at.warning)
        assert at.form_submit_button[0].disabled

    def test_ors_key_enables_chat_and_actions(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")
        at = _new_app().run()

        assert not at.exception
        assert not at.form_submit_button[0].disabled
        assert not any("OpenRouteService key is not set" in w.value for w in at.warning)

        at.session_state["workspace_tab_selector"] = "Chat Planner"
        at.run()
        assert not at.exception
        assert not at.chat_input[0].disabled

        at.session_state["workspace_tab_selector"] = "GPX Audit"
        at.run()
        assert not at.exception
        assert not at.form_submit_button[0].disabled

    def test_sidebar_ors_key_updates_routing_and_actions(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("ORS_API_KEY", raising=False)
        monkeypatch.setattr(mcp_server, "ORS_API_KEY", None)
        at = _new_app().run()
        assert at.form_submit_button[0].disabled

        at.sidebar.text_input[0].set_value("sidebar-key").run()
        assert not at.exception
        assert mcp_server.ORS_API_KEY == "sidebar-key"
        assert os.getenv("ORS_API_KEY") == "sidebar-key"
        assert not at.form_submit_button[0].disabled

        at.sidebar.text_input[0].set_value("").run()
        assert not at.exception
        assert mcp_server.ORS_API_KEY is None
        assert os.getenv("ORS_API_KEY") is None
        assert at.form_submit_button[0].disabled

    def test_sidebar_offers_remote_ai_engine_selection(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")

        at = _new_app()
        at.session_state["llm_engine"] = "OpenRouter"
        at.run()

        assert not at.exception
        labels = [item.label for item in at.sidebar.text_input]
        assert "OpenRouter API key" in labels
        assert "Model ID" in labels
        assert any("never written to disk" in item.value for item in at.sidebar.caption)

    def test_chat_planner_uses_the_selected_remote_model(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")

        captured: dict[str, Any] = {}

        def fake_load_remote(selection):
            captured["selection"] = selection
            return "fake-remote-model"

        monkeypatch.setattr("bikescout.app_llm.load_remote_llm", fake_load_remote)
        monkeypatch.setattr(
            "bikescout.app_llm.generate_tactical_response",
            lambda *args, **kwargs: json.dumps(
                {"briefing": "Remote ready.", "can_execute": False, "tool": None}
            ),
        )

        at = _new_app()
        at.session_state["llm_engine"] = "OpenRouter"
        at.session_state["remote_api_key_openrouter"] = "sk-test"
        at.session_state["remote_model_text_openrouter"] = "openai/gpt-5.4-mini"
        at.session_state["workspace_tab_selector"] = "Chat Planner"
        at.session_state["pending_chat_prompt"] = "45 km MTB loop near Trento"
        at.run()

        assert not at.exception
        selection = captured["selection"]
        assert selection.is_remote
        assert selection.provider == "openrouter"
        assert selection.api_key == "sk-test"
        assert selection.model_id == "openai/gpt-5.4-mini"
        assert at.session_state["messages"][-1]["content"] == "Remote ready."

    def test_openrouter_free_only_defaults_to_free_router(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")

        at = _new_app()
        at.session_state["llm_engine"] = "OpenRouter"
        at.session_state["remote_free_only_openrouter"] = True
        at.session_state["remote_model_text_openrouter"] = "openai/gpt-5.4-mini"
        at.run()

        assert not at.exception
        assert at.session_state["remote_model_text_openrouter"] == "openrouter/free"

    def test_openrouter_free_only_filters_loaded_models(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")

        at = _new_app()
        at.session_state["llm_engine"] = "OpenRouter"
        at.session_state["remote_free_only_openrouter"] = True
        at.session_state["remote_models_openrouter"] = [
            "openai/gpt-5.4-mini",
            "deepseek/deepseek-r1:free",
            "openrouter/free",
        ]
        at.session_state["remote_model_choice_openrouter"] = "openai/gpt-5.4-mini"
        at.run()

        assert not at.exception
        assert at.session_state["remote_model_choice_openrouter"] == "openrouter/free"

    def test_gpx_audit_shows_weather_and_model_provenance(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")
        result = {
            "status": "Success",
            "track_metrics": {"distance_km": 42.0, "total_ascent": 900, "max_altitude": 1800.0},
            "planning_tools": {
                "weather_forecast": {
                    "safety_advice": {"status": "Stable", "message": "Good conditions."},
                    "reference_conditions": {
                        "condition": "Clear",
                        "reference_hour_local": "09:00",
                        "day_temp_max": 24.0,
                        "window_temp_min": 12.0,
                        "window_temp_max": 20.0,
                        "window_rain_total_mm": 0.4,
                        "temperature_basis": "ride_window",
                    },
                },
            },
            "climb_analysis": [
                {
                    "km_start": 12.0,
                    "dist_km": 3.2,
                    "avg_grade": 7.5,
                    "category": "Cat 2",
                    "category_system": "bikescout.race.climb.v1",
                }
            ],
            "performance_simulation": [
                {
                    "climb": "Climb @ km 12.0 (Cat 2)",
                    "est_vam": 1100,
                    "target_wkg": 3.4,
                    "est_time_min": 18.2,
                    "simulation_basis": "Coarse steady-power climb simulation",
                    "confidence": "low",
                }
            ],
        }
        monkeypatch.setattr("bikescout.mcp_server.analyze_gpx_track", lambda **kwargs: result)

        at = _new_app()
        at.session_state["workspace_tab_selector"] = "GPX Audit"
        at.run()
        assert not at.exception

        at.text_input[0].set_value("/tmp/fake.gpx")
        at.form_submit_button[0].click().run()

        assert not at.exception
        caption_values = [caption.value for caption in at.caption]
        assert any("Ride window 12.0–20.0 °C" in value for value in caption_values)
        assert any("Ride window rain 0.4 mm" in value for value in caption_values)
        assert any("bikescout.race.climb.v1" in value for value in caption_values)
        assert any("Coarse steady-power climb simulation" in value for value in caption_values)
        assert any("bikescout.race.climb.v1" in str(table.value) for table in at.table)

    def test_rider_profile_fields_are_in_plan_tab(self, app_test):
        assert not any(button.key == "rider_profile_launcher" for button in app_test.sidebar.button)
        assert app_test.selectbox(key="rider_profile_fitness_level").value == "intermediate"
        assert app_test.number_input(key="rider_profile_weight").value == 75.0
        assert app_test.selectbox(key="rider_profile_gender").value == "male"

    def test_rider_profile_fields_absent_in_chat_tab(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        at = _new_app()
        at.session_state["workspace_tab_selector"] = "Chat Planner"
        at.run()

        assert not at.exception
        assert not any(button.key == "rider_profile_launcher" for button in at.sidebar.button)
        assert not any(box.key == "rider_profile_fitness_level" for box in at.selectbox)

    def test_rider_profile_fields_edit_defaults(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        at = _new_app()
        at.session_state["rider_profile_fitness_level"] = "pro"
        at.session_state["rider_profile_weight"] = 82.0
        at.run()

        assert not at.exception
        assert at.selectbox(key="rider_profile_fitness_level").value == "pro"
        assert at.number_input(key="rider_profile_weight").value == 82.0
        assert at.session_state["rider_profile"]["fitness_level"] == "pro"
        assert at.session_state["rider_profile"]["weight_kg"] == 82.0
        assert not any(button.key == "rider_profile_done" for button in at.button)


FAKE_MISSION_RESULT = {
    "status": "Success",
    "target_date": "2026-11-28",
    "warnings": [
        {
            "code": "weather_unavailable",
            "message": "Weather provider did not return a usable forecast.",
            "source": "weather",
            "severity": "warning",
        }
    ],
    "info": {
        "route_type": "Round Trip",
        "distance_km": 30,
        "ascent_m": 300,
        "difficulty": "Easy",
        "surface_analysis": {
            "tactical_briefing": {
                "avg_gradient": "2.4%",
                "climb_category": "C3 - Challenging",
                "avg_climb_gradient": "7.1%",
                "max_gradient": 22.5,
                "data_confidence": 0.82,
                "technical_difficulty": {
                    "label": "S2 - Technical",
                    "confidence": 0.75,
                    "source": "osm:mtb_scale",
                },
                "climb_list": [
                    {
                        "start_index": 12,
                        "end_index": 48,
                        "length_m": 1800.0,
                        "gain_m": 120.0,
                        "avg_gradient": 6.7,
                        "max_gradient": 22.5,
                        "summit_elevation_m": 1120.0,
                        "fiets_index": 2.4,
                        "category": "C3 - Challenging",
                    }
                ],
                "terrain_analysis": {
                    "noise_floor_m": 0.6,
                    "profile_points": 240,
                    "profile_length_m": 30000.0,
                    "warnings": [
                        "Micro-pitch up to 22.5%: expect hike-a-bike or high battery drain."
                    ],
                },
            },
            "metadata": {
                "elevation_source": "ORS geometry elevation (offline terrain engine)",
                "terrain_algorithm_id": "bikescout.terrain.fiets.v1",
                "difficulty_model_id": "bikescout.scout.difficulty.v1",
                "performance_model_id": "bikescout.scout.vam.v1",
            },
            "surface_breakdown": [{"type": "Paved", "percentage": "60%"}],
            "mechanical_setup": {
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
                    "advice": ["Tire Inserts Recommended (rear wheel first) for S3+ terrain"],
                    "warnings": [],
                    "confidence": "low",
                    "model_basis": "Heuristic, uncalibrated",
                    "pressure_bounds_psi": {"min_psi": 12.0, "max_psi": 55.0},
                    "calibration_note": "Validate with a field pressure test.",
                    "tactical_display": '29" wheels | F: 19.9 PSI | R: 25.4 PSI [Standard Setup]',
                },
                "compatible": True,
                "safety_warnings": [],
            },
        },
    },
    "conditions": {
        "weather": [
            {"time": "06:00", "temp": 12, "app_temp": 12, "rain_prob": 0, "wind": 5},
            {"time": "09:00", "temp": 14, "app_temp": 14, "rain_prob": 10, "wind": 4},
        ],
        "max_temp_detected": "18.0°C",
        "day_temp_max": "22.0°C",
        "max_temp_basis": "ride_window",
        "weather_window": {"start": 9, "end": 11, "basis": "duration_aware"},
        "safety_advice": {
            "status": "Stable",
            "wind_risk_score": 3,
            "gear_advice": "Take a light jacket.",
            "message": "Good conditions.",
        },
        "mud_risk": {
            "tactical_analysis": {
                "mud_risk_score": "low",
                "dry_time_eta": "2h",
                "traction_risk": {
                    "level": "Good",
                    "advice": "Normal traction expected.",
                },
                "trail_damage_risk": {
                    "level": "Low",
                    "advice": "Minimal damage expected.",
                },
            },
            "environmental_context": {"total_rain_72h_mm": 0},
        },
    },
    "logistics": {
        "nearby_amenities": [
            {
                "name": "Trento Fountain",
                "type": "water",
                "distance_m": 300,
                "location": {"latitude": 45.51, "longitude": 11.90},
            },
        ],
        "nutrition_plan": {
            "mission_nutrition_briefing": {
                "fluids": {"total_liters": 2.5, "hourly_average_ml": 600},
                "carbohydrates": {"total_grams": 90, "hourly_target_g": 25},
                "electrolytes": {"total_sodium_mg": 800, "hourly_sodium_mg": 200},
                "tactical_advice": ["Carry enough water."],
            }
        },
    },
}


class TestPlanFlow:
    def test_plan_tab_submit_renders_mission_results(self, tmp_path, monkeypatch, capsys):
        # Stub the network layer so the full plan-tab -> chat-planner flow runs offline.
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")
        fake_geo = SimpleNamespace(status="Success", lat=45.51, lon=11.90, display_name="Trento")
        monkeypatch.setattr(
            "bikescout.mcp_server.geocode_location",
            lambda location_name, language="en": fake_geo,
        )
        scout_calls = []

        def fake_scout(**kwargs):
            scout_calls.append(kwargs)
            return FAKE_MISSION_RESULT

        monkeypatch.setattr("bikescout.mcp_server.trail_scout_simple", fake_scout)

        at = _new_app().run()
        assert not at.exception

        at.text_input(key="guided_start_location").set_value("Trento")
        at.number_input(key="guided_weather_window_start").set_value(8)
        at.number_input(key="guided_weather_window_end").set_value(11)
        at.form_submit_button[0].click().run()

        assert not at.exception
        assert at.session_state["mission_context"]["location_name"] == "Trento"
        assert at.session_state["mission_context"]["weather_window_start_hour"] == 8
        assert at.session_state["mission_context"]["weather_window_end_hour"] == 11
        assert "Trento" in at.session_state["mission_history"][0]
        assert at.session_state["messages"]
        assert at.session_state["messages"][-1]["role"] == "assistant"
        assert "Mission generated successfully" in at.session_state["messages"][-1]["content"]
        assert not any("TACTICAL MISSION OVERVIEW" in m.value for m in at.markdown)
        assert any("Trento Fountain" in m.value for m in at.markdown)

        markdown_values = [m.value for m in at.markdown]
        assert any("bs-date-box" in value and "Analysis date" in value for value in markdown_values)
        assert any("bs-tag-row" in value for value in markdown_values)
        assert sum(value.count("bs-tag-chip") for value in markdown_values) >= 2
        assert any("Reported route length" in value for value in markdown_values)
        assert not any("Target route length" in value for value in markdown_values)
        assert any("Data confidence" in value and "82%" in value for value in markdown_values)
        assert any(
            "Technical grade" in value and "S2 - Technical" in value for value in markdown_values
        )

        caption_values = [caption.value for caption in at.caption]
        assert any("Elevation source" in value for value in caption_values)
        assert not any("weather_unavailable" in value for value in caption_values)
        assert any("Ride window 09:00–11:00" in value for value in caption_values)

        expander_labels = [expander.label for expander in at.expander]
        assert "Climb list" in expander_labels
        assert "Mechanical setup" in expander_labels
        assert not any(
            "Engine debug" in label or "Engine response" in label or "Analysis advisories" in label
            for label in expander_labels
        )

        technician_output = capsys.readouterr().out
        assert "ENGINE_REQUEST" in technician_output
        assert "ENGINE_RESPONSE" in technician_output
        assert "ANALYSIS_ADVISORIES" in technician_output
        assert "weather_unavailable" in technician_output

        assert not any("Max gradient" in value for value in markdown_values)
        assert not any("Profile points" in value for value in markdown_values)
        assert not any("Terrain warnings" in value for value in expander_labels)
        assert not any(
            "Models:" in value or "bikescout.terrain.fiets.v1" in value for value in caption_values
        )
        assert not any("Bounds: 12–55 PSI" in value for value in caption_values)
        assert not any("Model: **" in value for value in caption_values)
        assert any("18.0°C" in value for value in markdown_values)
        assert any("F: 19.9 / R: 25.4 PSI" in value for value in markdown_values)
        assert any("Tire Inserts Recommended" in value for value in markdown_values)

        climb_tables = [
            table.value for table in at.dataframe if "C3 - Challenging" in str(table.value)
        ]
        assert climb_tables
        climb_row = climb_tables[0].iloc[0]
        assert climb_row["Gain (m)"] == "120.0"
        assert climb_row["Length (km)"] == "1.80"
        assert scout_calls
        assert 3 <= scout_calls[0]["complexity"] <= 5
        assert scout_calls[0]["weather_window_start_hour"] == 8
        assert scout_calls[0]["weather_window_end_hour"] == 11

    def test_guided_rejects_inverted_ride_window(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")
        scout_calls = []
        monkeypatch.setattr(
            "bikescout.mcp_server.trail_scout_simple",
            lambda **kwargs: scout_calls.append(kwargs),
        )

        at = _new_app().run()
        at.number_input(key="guided_weather_window_start").set_value(15)
        at.number_input(key="guided_weather_window_end").set_value(9)
        at.text_input(key="guided_start_location").set_value("Trento")
        at.form_submit_button[0].click().run()

        assert not at.exception
        assert any("end hour must be at or after" in e.value for e in at.error)
        assert scout_calls == []

    def test_chat_planner_passes_and_preserves_explicit_ride_window(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")
        fake_geo = SimpleNamespace(status="Success", lat=45.51, lon=11.90, display_name="Trento")
        monkeypatch.setattr(
            "bikescout.mcp_server.geocode_location",
            lambda location_name, language="en": fake_geo,
        )
        scout_calls = []

        def fake_scout(**kwargs):
            scout_calls.append(kwargs)
            return FAKE_MISSION_RESULT

        monkeypatch.setattr("bikescout.mcp_server.trail_scout_simple", fake_scout)
        model_path = tmp_path / "fake.gguf"
        model_path.write_bytes(b"")
        monkeypatch.setattr("bikescout.app_llm.get_local_model_path", lambda name: str(model_path))
        monkeypatch.setattr("bikescout.app_llm.load_llm", lambda *args, **kwargs: object())
        monkeypatch.setattr(
            "bikescout.app_llm.generate_tactical_response",
            lambda *args, **kwargs: json.dumps(
                {
                    "briefing": "Ride window set.",
                    "can_execute": True,
                    "tool": {
                        "name": "trail_scout_simple",
                        "args": {
                            "location_name": "Trento",
                            "bike_type": "mtb",
                            "tire_size": "29",
                            "weather_window_start_hour": 8,
                            "weather_window_end_hour": 12,
                        },
                    },
                }
            ),
        )

        at = _new_app()
        at.session_state["workspace_tab_selector"] = "Chat Planner"
        at.session_state["pending_chat_prompt"] = (
            "30 km MTB loop near Trento, weather window 08:00-12:00"
        )
        at.run()

        assert not at.exception
        assert scout_calls
        assert scout_calls[0]["weather_window_start_hour"] == 8
        assert scout_calls[0]["weather_window_end_hour"] == 12
        assert at.session_state["mission_context"]["weather_window_start_hour"] == 8
        assert at.session_state["mission_context"]["weather_window_end_hour"] == 12

    def test_chat_planner_tolerates_trailing_text_after_json(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")
        fake_geo = SimpleNamespace(status="Success", lat=45.51, lon=11.90, display_name="Trento")
        monkeypatch.setattr(
            "bikescout.mcp_server.geocode_location",
            lambda location_name, language="en": fake_geo,
        )
        scout_calls = []
        monkeypatch.setattr(
            "bikescout.mcp_server.trail_scout_simple",
            lambda **kwargs: (scout_calls.append(kwargs), FAKE_MISSION_RESULT)[1],
        )
        model_path = tmp_path / "fake.gguf"
        model_path.write_bytes(b"")
        monkeypatch.setattr("bikescout.app_llm.get_local_model_path", lambda name: str(model_path))
        monkeypatch.setattr("bikescout.app_llm.load_llm", lambda *args, **kwargs: object())
        payload = json.dumps(
            {
                "briefing": "Remote planner ready.",
                "can_execute": True,
                "tool": {
                    "name": "trail_scout_simple",
                    "args": {
                        "location_name": "Trento",
                        "bike_type": "mtb",
                        "tire_size": "29",
                    },
                },
            }
        )
        monkeypatch.setattr(
            "bikescout.app_llm.generate_tactical_response",
            lambda *args, **kwargs: f"{payload}\n\nLet me know if you need anything else.",
        )

        at = _new_app()
        at.session_state["workspace_tab_selector"] = "Chat Planner"
        at.session_state["pending_chat_prompt"] = "30 km MTB loop near Trento"
        at.run()

        assert not at.exception
        assert scout_calls
        assert at.session_state["mission_context"]["location_name"] == "Trento"

    def test_chat_planner_applies_learned_rider_knowledge(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")
        fake_geo = SimpleNamespace(
            status="Success", lat=45.32, lon=11.65, display_name="Colli Euganei, Italy"
        )
        monkeypatch.setattr(
            "bikescout.mcp_server.geocode_location",
            lambda location_name, language="en": fake_geo,
        )
        scout_calls = []
        monkeypatch.setattr(
            "bikescout.mcp_server.trail_scout_simple",
            lambda **kwargs: (scout_calls.append(kwargs), FAKE_MISSION_RESULT)[1],
        )
        model_path = tmp_path / "fake.gguf"
        model_path.write_bytes(b"")
        monkeypatch.setattr("bikescout.app_llm.get_local_model_path", lambda name: str(model_path))
        monkeypatch.setattr("bikescout.app_llm.load_llm", lambda *args, **kwargs: object())
        monkeypatch.setattr(
            "bikescout.app_llm.generate_tactical_response",
            lambda *args, **kwargs: json.dumps(
                {
                    "briefing": "Learned defaults.",
                    "can_execute": True,
                    "tool": {
                        "name": "trail_scout_simple",
                        "args": {
                            "location_name": "Colli Euganei",
                            "bike_type": "gravel",
                            "tire_size": "700c",
                            "complexity": 5,
                            "fitness_level": "pro",
                        },
                    },
                }
            ),
        )

        at = _new_app()
        user_id = int(at.session_state["auth_user"]["id"])
        for _ in range(3):
            ride_id = ride_log.save_ride(
                user_id=user_id,
                prompt="Gravel feedback ride",
                briefing="Briefing",
                result={"status": "Success", "info": {"distance_km": 40.0, "difficulty": "Hard"}},
                bike_type="gravel",
                location_name="Colli Euganei, Italy",
            )
            ride_log.save_feedback(
                ride_id,
                user_id=user_id,
                route_fit="matched",
                conditions="as_forecast",
                fueling="right",
                effort="too_hard",
                distance_fit="too_long",
                rating=3,
            )

        at.session_state["workspace_tab_selector"] = "Chat Planner"
        at.session_state["pending_chat_prompt"] = "Gravel loop near Colli Euganei"
        at.run()

        assert not at.exception
        assert scout_calls
        assert scout_calls[0]["fitness_level"] == "beginner"
        assert scout_calls[0]["distance_flex_percent"] == 20
        assert scout_calls[0]["complexity"] == 3

    def test_chat_planner_follow_up_keeps_previous_ride_window(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")
        fake_geo = SimpleNamespace(status="Success", lat=45.51, lon=11.90, display_name="Trento")
        monkeypatch.setattr(
            "bikescout.mcp_server.geocode_location",
            lambda location_name, language="en": fake_geo,
        )
        scout_calls = []
        monkeypatch.setattr(
            "bikescout.mcp_server.trail_scout_simple",
            lambda **kwargs: (scout_calls.append(kwargs), FAKE_MISSION_RESULT)[1],
        )
        model_path = tmp_path / "fake.gguf"
        model_path.write_bytes(b"")
        monkeypatch.setattr("bikescout.app_llm.get_local_model_path", lambda name: str(model_path))
        monkeypatch.setattr("bikescout.app_llm.load_llm", lambda *args, **kwargs: object())
        monkeypatch.setattr(
            "bikescout.app_llm.generate_tactical_response",
            lambda *args, **kwargs: json.dumps(
                {
                    "briefing": "Follow-up.",
                    "can_execute": True,
                    "tool": {
                        "name": "trail_scout_simple",
                        "args": {
                            "location_name": "Trento",
                            "bike_type": "mtb",
                            "tire_size": "29",
                        },
                    },
                }
            ),
        )

        at = _new_app()
        at.session_state["workspace_tab_selector"] = "Chat Planner"
        at.session_state["mission_context"] = {
            "location_name": "Trento",
            "latitude": 45.51,
            "longitude": 11.90,
            "weather_window_start_hour": 7,
            "weather_window_end_hour": 10,
        }
        at.session_state["pending_chat_prompt"] = "Make it a bit harder"
        at.run()

        assert not at.exception
        assert scout_calls
        assert scout_calls[0]["weather_window_start_hour"] == 7
        assert scout_calls[0]["weather_window_end_hour"] == 10

    def test_chat_planner_merges_venue_with_town_for_geocoding(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")
        geo_queries: list[str] = []

        def fake_geocode(location_name, language="en"):
            geo_queries.append(location_name)
            return SimpleNamespace(
                status="Success", lat=41.74, lon=12.70, display_name="Rocca di Papa"
            )

        monkeypatch.setattr("bikescout.mcp_server.geocode_location", fake_geocode)
        monkeypatch.setattr(
            "bikescout.mcp_server.trail_scout_simple", lambda **kwargs: FAKE_MISSION_RESULT
        )
        model_path = tmp_path / "fake.gguf"
        model_path.write_bytes(b"")
        monkeypatch.setattr("bikescout.app_llm.get_local_model_path", lambda name: str(model_path))
        monkeypatch.setattr("bikescout.app_llm.load_llm", lambda *args, **kwargs: object())
        monkeypatch.setattr(
            "bikescout.app_llm.generate_tactical_response",
            lambda *args, **kwargs: json.dumps(
                {
                    "briefing": "Venue mission.",
                    "can_execute": True,
                    "tool": {
                        "name": "trail_scout_simple",
                        "args": {
                            "location_name": "La Foresta Restaurant",
                            "bike_type": "mtb",
                            "tire_size": "29",
                        },
                    },
                }
            ),
        )

        at = _new_app()
        at.session_state["workspace_tab_selector"] = "Chat Planner"
        at.session_state["pending_chat_prompt"] = (
            "Vorrei una ride partendo dal ristorante La Foresta a Rocca di papa"
        )
        at.run()

        assert not at.exception
        assert geo_queries
        assert geo_queries[0] == "La Foresta Restaurant, Rocca di papa"

    def test_chat_planner_trace_records_raw_args_and_decision(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ORS_API_KEY", "test-key")
        fake_geo = SimpleNamespace(status="Success", lat=45.51, lon=11.90, display_name="Trento")
        monkeypatch.setattr("bikescout.mcp_server.geocode_location", lambda **kwargs: fake_geo)
        monkeypatch.setattr(
            "bikescout.mcp_server.trail_scout_simple", lambda **kwargs: FAKE_MISSION_RESULT
        )
        model_path = tmp_path / "fake.gguf"
        model_path.write_bytes(b"")
        monkeypatch.setattr("bikescout.app_llm.get_local_model_path", lambda name: str(model_path))
        monkeypatch.setattr("bikescout.app_llm.load_llm", lambda *args, **kwargs: object())
        monkeypatch.setattr(
            "bikescout.app_llm.generate_tactical_response",
            lambda *args, **kwargs: json.dumps(
                {
                    "briefing": "Traced.",
                    "can_execute": True,
                    "tool": {
                        "name": "trail_scout_simple",
                        "args": {"location_name": "Trento", "bike_type": "road"},
                    },
                }
            ),
        )
        spy = SpyTrace()

        @contextmanager
        def fake_turn_trace(**kwargs):
            yield spy

        monkeypatch.setattr("bikescout.app_observability.turn_trace", fake_turn_trace)
        monkeypatch.setattr(
            "bikescout.app_observability.get_or_create_session_id", lambda: "session-1"
        )

        at = _new_app()
        at.session_state["workspace_tab_selector"] = "Chat Planner"
        at.session_state["pending_chat_prompt"] = "30 km road loop near Trento"
        at.run()

        assert not at.exception
        assert spy.normalizations
        raw_args, effective_args = spy.normalizations[0]
        assert raw_args["bike_type"] == "road"
        assert "latitude" not in raw_args
        assert effective_args["latitude"] == 45.51
        assert spy.tool_calls[0]["name"] == "trail_scout_simple"
        assert len(spy.decisions) == 1
        assert spy.output is not None

    def test_climb_profile_dialog_opens_for_long_climb(self, tmp_path):
        climb_path = tmp_path / "bs_altimetry_fixed_climb_1.png"
        climb_path.write_bytes(PNG_1PX)
        climb = {
            "category": "C3 - Challenging",
            "length_m": 1800.0,
            "gain_m": 120.0,
            "summit_elevation_m": 1120.0,
        }
        script = f"""
import streamlit as st
st.session_state["climb_list_table"] = {{"selection": {{"rows": [], "columns": [], "cells": []}}}}
if "dialog_shown" not in st.session_state:
    st.session_state["dialog_shown"] = True
    from bikescout.app_ui_helpers import _render_climb_profile_dialog
    _render_climb_profile_dialog(1, {climb!r}, {str(climb_path)!r})
"""
        at = AppTest.from_string(script)
        at.run()

        assert not at.exception
        captions = [caption.value for caption in at.caption]
        assert any("Climb 1" in value for value in captions)
        assert any("1000.0 m → 1120.0 m · 1.80 km · 120.0 m gained" in value for value in captions)
        assert not any(button.key == "climb_profile_done" for button in at.button)

    def test_selected_climb_dialog_does_not_reopen_on_rerun(self, tmp_path):
        (tmp_path / "bs_altimetry_fixed.png").write_bytes(PNG_1PX)
        (tmp_path / "bs_altimetry_fixed_climb_1.png").write_bytes(PNG_1PX)
        result = deepcopy(FAKE_MISSION_RESULT)
        result["elevation_profile_path"] = str(tmp_path / "bs_altimetry_fixed.png")
        script = f"""
import streamlit as st
from bikescout.app_ui_helpers import render_route_results
st.session_state["climb_list_table"] = {{"selection": {{"rows": [0], "columns": [], "cells": []}}}}
render_route_results({result!r})
"""
        at = AppTest.from_string(script)
        at.run()

        assert not at.exception
        assert any("Climb 1" in caption.value for caption in at.caption)
        assert not any(button.key == "climb_profile_done" for button in at.button)

        at.run()

        assert not at.exception
        assert not any("Climb 1" in caption.value for caption in at.caption)
