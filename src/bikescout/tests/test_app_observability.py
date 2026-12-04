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

from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from bikescout import app_observability as obs


class FakeObservation:
    def __init__(self, name: str, as_type: str | None = None) -> None:
        self.name = name
        self.as_type = as_type
        self.trace_id = "abc123"
        self.initial: dict[str, Any] = {}
        self.updates: list[dict[str, Any]] = []

    def update(self, **kwargs: Any) -> None:
        self.updates.append(kwargs)


class FakeClient:
    def __init__(self) -> None:
        self.observations: list[FakeObservation] = []
        self.scores: list[dict[str, Any]] = []

    @contextmanager
    def start_as_current_observation(self, **kwargs: Any) -> Iterator[FakeObservation]:
        observation = FakeObservation(str(kwargs.get("name")), kwargs.get("as_type"))
        observation.initial = kwargs
        self.observations.append(observation)
        yield observation

    def get_current_trace_id(self) -> str:
        return "trace-123"

    def create_score(self, **kwargs: Any) -> None:
        self.scores.append(kwargs)


class TestConfiguration:
    @pytest.fixture(autouse=True)
    def _assume_extra_installed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(obs, "_langfuse_available", lambda: True)

    def test_disabled_by_flag_even_with_keys(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
        monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
        monkeypatch.setenv("BIKESCOUT_LANGFUSE_ENABLED", "0")
        assert obs.is_enabled() is False

    def test_enabled_with_keys_and_default_flag(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
        monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
        monkeypatch.delenv("BIKESCOUT_LANGFUSE_ENABLED", raising=False)
        assert obs.is_enabled() is True

    def test_disabled_without_keys(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
        monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
        monkeypatch.setenv("BIKESCOUT_LANGFUSE_ENABLED", "1")
        assert obs.is_enabled() is False

    def test_disabled_without_observability_extra(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
        monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
        monkeypatch.setattr(obs, "_langfuse_available", lambda: False)
        assert obs.is_enabled() is False

    def test_session_id_is_stable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        state: dict[str, Any] = {}
        monkeypatch.setattr(obs, "st", SimpleNamespace(session_state=state))
        first = obs.get_or_create_session_id()
        assert first == obs.get_or_create_session_id()
        assert state[obs.SESSION_ID_KEY] == first


class TestSanitization:
    def test_drops_personal_fields_and_coarsens_coordinates(self) -> None:
        payload = {
            "latitude": 45.46427,
            "longitude": 9.19053,
            "weight_kg": 82.5,
            "gender": "female",
            "sweat_rate_ml_per_hour": 700,
            "battery_wh": 625,
            "location_name": "Trento",
        }
        cleaned = obs.sanitize(payload)
        assert cleaned == {
            "latitude": 45.46,
            "longitude": 9.19,
            "location_name": "Trento",
        }

    def test_truncates_long_text(self) -> None:
        assert obs.sanitize({"briefing": "x" * 700})["briefing"] == "x" * obs.MAX_TEXT_LENGTH

    def test_maps_token_counters_to_exclusive_buckets(self) -> None:
        assert obs.langfuse_usage(
            {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150}
        ) == {"input": 120, "output": 30, "total": 150}
        assert obs.langfuse_usage(None) == {}

    def test_argument_diff_excludes_sensitive_keys(self) -> None:
        raw = {"bike_type": "road", "distance": 40, "weight_kg": 70}
        effective = {
            "bike_type": "mtb",
            "total_length_km": 40,
            "latitude": 45.46,
            "longitude": 9.19,
            "weight_kg": 82,
        }
        result = obs.argument_differences(raw, effective)
        assert result["overridden_keys"] == ["bike_type"]
        assert result["override_count"] == 1
        assert "added_keys" in result and "total_length_km" in result["added_keys"]
        assert "removed_keys" in result and "distance" in result["removed_keys"]
        assert "weight_kg" not in result["overridden_keys"]
        assert result["effective_has_required"] is True


class TestDistanceTargetCheck:
    def test_match_within_default_tolerance(self) -> None:
        effective = {"total_length_km": 25.0}
        output = {"info": {"distance_km": 27.18}}
        check = obs.distance_target_check(effective, output)
        assert check is not None
        assert check["match"] is True
        assert check["lower_km"] == 22.5
        assert check["upper_km"] == 27.5
        assert check["deviation_percent"] == 8.7

    def test_outside_tolerance_reports_the_deviation(self) -> None:
        effective = {"total_length_km": 25.0, "distance_flex_percent": 10}
        output = {"info": {"distance_km": 119.41}}
        check = obs.distance_target_check(effective, output)
        assert check is not None
        assert check["match"] is False
        assert check["reported_km"] == 119.41
        assert check["deviation_percent"] == 377.6

    def test_flex_percent_is_clamped(self) -> None:
        effective = {"total_length_km": 25.0, "distance_flex_percent": 99}
        check = obs.distance_target_check(effective, {"info": {"distance_km": 31.0}})
        assert check is not None and check["match"] is True
        effective = {"total_length_km": 25.0, "distance_flex_percent": 0}
        check = obs.distance_target_check(effective, {"info": {"distance_km": 31.0}})
        assert check is not None and check["match"] is False

    @pytest.mark.parametrize(
        ("effective", "output"),
        [
            ({"dest_latitude": 45.0, "dest_longitude": 9.0}, {"info": {"distance_km": 40.0}}),
            ({"total_length_km": 25.0}, {"status": "Success"}),
            ({"total_length_km": 0}, {"info": {"distance_km": 25.0}}),
            ({"total_length_km": 25.0}, {"info": {"distance_km": True}}),
            ({"total_length_km": 25.0}, None),
            (None, {"info": {"distance_km": 25.0}}),
        ],
    )
    def test_missing_or_invalid_numbers_emit_no_check(self, effective: Any, output: Any) -> None:
        assert obs.distance_target_check(effective, output) is None


class TestInteractionQuality:
    def test_perfect_turn_scores_one(self) -> None:
        metrics = {"override_count": 0, "effective_has_required": True}
        decision = {"warning_count": 0, "verdict": "GO"}
        assert obs.interaction_quality(metrics, decision, True) == 1.0

    def test_no_go_and_warnings_are_not_penalized(self) -> None:
        metrics = {"override_count": 0, "effective_has_required": True}
        decision = {"warning_count": 4, "verdict": "NO-GO", "gonogo_error": None}
        assert obs.interaction_quality(metrics, decision, True) == 1.0

    def test_caution_is_not_penalized(self) -> None:
        metrics = {"override_count": 0, "effective_has_required": True}
        decision = {"warning_count": 1, "verdict": "CAUTION", "gonogo_error": None}
        assert obs.interaction_quality(metrics, decision, True) == 1.0

    def test_degraded_turn_loses_weighted_signals(self) -> None:
        metrics = {"override_count": 3, "effective_has_required": True}
        decision = {"warning_count": 2, "verdict": "NO-GO"}
        assert obs.interaction_quality(metrics, decision, True) == 0.65

    def test_tool_failure_is_penalized(self) -> None:
        metrics = {"override_count": 0, "effective_has_required": True}
        assert obs.interaction_quality(metrics, None, False) == 0.60

    def test_no_tool_dispatch_has_no_score(self) -> None:
        assert obs.interaction_quality(None, None, None) is None


class TestTracing:
    def test_client_failure_falls_back_to_noop(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(obs, "is_enabled", lambda: True)

        def broken_client() -> None:
            raise RuntimeError("client init failed")

        monkeypatch.setattr(obs, "_get_client", broken_client)
        with obs.turn_trace("session", "hello", "Qwen") as trace:
            assert type(trace) is obs.TurnTrace

    def test_disabled_trace_is_noop(self) -> None:
        with obs.turn_trace("session", "hello", "Qwen") as trace:
            assert isinstance(trace, obs.TurnTrace)
            with trace.llm_generation("Qwen", {"messages": []}) as generation:
                generation.output = "{}"
            with trace.tool_call("trail_scout_simple", {}) as tool:
                tool.output = {"status": "Success"}
            trace.record_normalization({}, {})
            trace.record_decision(warnings=[], gonogo={}, gonogo_error=None)
            trace.set_output({"briefing": "ok"})

    def test_trace_id_failure_does_not_break_the_turn(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class BrokenTraceIdClient(FakeClient):
            def get_current_trace_id(self) -> str:
                raise RuntimeError("trace context unavailable")

        monkeypatch.setattr(obs, "is_enabled", lambda: True)
        monkeypatch.setattr(obs, "_get_client", lambda: BrokenTraceIdClient())
        monkeypatch.setattr(obs, "_propagate", lambda session_id, model_name: nullcontext())

        with obs.turn_trace("session", "hello", "Qwen") as trace:
            assert trace.trace_id is None
            trace.set_output({"briefing": "ok"})

    def test_enabled_trace_correlates_generation_normalization_and_tool(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = FakeClient()
        monkeypatch.setattr(obs, "is_enabled", lambda: True)
        monkeypatch.setattr(obs, "_get_client", lambda: client)
        monkeypatch.setattr(obs, "_propagate", lambda session_id, model_name: nullcontext())

        with obs.turn_trace("session-1", "30 km loop", "Qwen") as trace:
            assert trace.trace_id == "trace-123"
            with trace.llm_generation(
                "Qwen", {"messages": [{"role": "user", "content": "x" * 700}]}
            ) as generation:
                generation.output = '{"briefing": "ok"}'
                generation.usage = {
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "total_tokens": 120,
                }
            with trace.tool_call(
                "trail_scout_simple", {"latitude": 45.46427, "weight_kg": 82}
            ) as tool:
                tool.output = {"status": "Success"}
            trace.record_normalization(
                {"bike_type": "road", "distance": 30},
                {
                    "bike_type": "mtb",
                    "latitude": 45.46427,
                    "longitude": 9.19053,
                    "total_length_km": 30,
                },
            )
            trace.record_decision(
                warnings=["mud risk elevated"],
                gonogo={"planner_report": {"verdict": "CAUTION"}},
                gonogo_error=None,
            )
            trace.set_output({"briefing": "ok"})

        names = [observation.name for observation in client.observations]
        assert names == [
            obs.TRACE_NAME,
            obs.GENERATION_NAME,
            obs.TOOL_NAME,
            obs.NORMALIZATION_NAME,
            obs.DECISION_NAME,
        ]
        generation = client.observations[1]
        assert generation.initial["as_type"] == "generation"
        assert generation.initial["model"] == "Qwen"
        assert generation.initial["input"]["messages"][0]["content"] == "x" * obs.MAX_TEXT_LENGTH
        assert generation.updates[0]["usage_details"] == {
            "input": 100,
            "output": 20,
            "total": 120,
        }
        tool = client.observations[2]
        assert tool.initial["as_type"] == "tool"
        assert tool.initial["input"] == {"latitude": 45.46}
        assert tool.updates[0]["output"] == {"status": "Success"}
        decision = client.observations[4]
        assert decision.initial["as_type"] == "span"
        assert decision.initial["input"] == {"warnings": ["mud risk elevated"]}
        assert decision.initial["output"]["verdict"] == "CAUTION"
        assert [score["name"] for score in client.scores] == [
            "normalization_override_count",
            "normalization_required_args",
            "ride_warning_count",
            "ride_verdict",
            "interaction_quality",
        ]
        assert client.scores[0]["value"] == 1.0
        assert client.scores[1]["value"] == 1.0
        assert client.scores[2]["value"] == 1.0
        assert client.scores[3]["value"] == "CAUTION"
        assert client.scores[3]["data_type"] == "CATEGORICAL"
        assert client.scores[4]["value"] == pytest.approx(0.88, abs=0.01)
        assert all(score["trace_id"] == "trace-123" for score in client.scores)

    @pytest.mark.parametrize(
        ("reported_km", "expected"),
        [(27.18, 1.0), (119.41, 0.0)],
    )
    def test_trace_emits_distance_target_score(
        self, monkeypatch: pytest.MonkeyPatch, reported_km: float, expected: float
    ) -> None:
        client = FakeClient()
        monkeypatch.setattr(obs, "is_enabled", lambda: True)
        monkeypatch.setattr(obs, "_get_client", lambda: client)
        monkeypatch.setattr(obs, "_propagate", lambda session_id, model_name: nullcontext())

        with obs.turn_trace("session-1", "25 km loop", "Qwen") as trace:
            with trace.tool_call("trail_scout_simple", {}) as tool:
                tool.output = {"status": "Success", "info": {"distance_km": reported_km}}
            trace.record_normalization(
                {"distance": 25},
                {
                    "latitude": 45.0,
                    "longitude": 9.0,
                    "total_length_km": 25,
                    "distance_flex_percent": 10,
                },
            )
            trace.record_decision(
                warnings=[
                    {
                        "code": "distance_tolerance_exceeded",
                        "message": "outside tolerance",
                    }
                ],
                gonogo={"planner_report": {"verdict": "GO"}},
                gonogo_error=None,
            )
            trace.set_output({"briefing": "ok"})

        assert [score["name"] for score in client.scores] == [
            "normalization_override_count",
            "normalization_required_args",
            "distance_target_match",
            "ride_warning_count",
            "ride_verdict",
            "interaction_quality",
        ]
        score = client.scores[2]
        assert score["value"] == expected
        assert score["data_type"] == "NUMERIC"
        assert score["trace_id"] == "trace-123"
        assert f"{reported_km:g} km" in score["comment"]
        assert "25 km target" in score["comment"]


class TestRideFeedbackScores:
    def test_disabled_observability_skips_scoring(self) -> None:
        assert obs.score_ride_feedback("trace-1", verdict_accuracy=1.0, user_rating=5) is False

    def test_missing_trace_id_skips_scoring(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(obs, "is_enabled", lambda: True)
        assert obs.score_ride_feedback(None, verdict_accuracy=1.0, user_rating=5) is False

    def test_scores_are_attached_to_the_original_trace(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = FakeClient()
        monkeypatch.setattr(obs, "is_enabled", lambda: True)
        monkeypatch.setattr(obs, "_get_client", lambda: client)

        sent = obs.score_ride_feedback("trace-original", verdict_accuracy=0.5, user_rating=4)

        assert sent is True
        assert [score["name"] for score in client.scores] == [
            "verdict_accuracy",
            "user_rating",
        ]
        assert client.scores[0]["trace_id"] == "trace-original"
        assert client.scores[0]["value"] == pytest.approx(0.5)
        assert client.scores[1]["value"] == pytest.approx(4.0)
        assert all(score["data_type"] == "NUMERIC" for score in client.scores)

    def test_score_failures_are_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        class BrokenClient(FakeClient):
            def create_score(self, **kwargs: Any) -> None:
                raise RuntimeError("score endpoint unavailable")

        monkeypatch.setattr(obs, "is_enabled", lambda: True)
        monkeypatch.setattr(obs, "_get_client", lambda: BrokenClient())

        assert obs.score_ride_feedback("trace-1", verdict_accuracy=1.0, user_rating=5) is False
