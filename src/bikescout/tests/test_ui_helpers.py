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

from unittest.mock import MagicMock

import bikescout.app_ui_helpers as ui_helpers


class TestShortDifficultyLabel:
    def test_strips_descriptive_parenthetical(self):
        assert (
            ui_helpers.short_difficulty_label("Expert (Challenging distance or very steep climbs)")
            == "Expert"
        )
        assert ui_helpers.short_difficulty_label("Advanced (Requires good fitness)") == "Advanced"

    def test_keeps_plain_statuses(self):
        assert ui_helpers.short_difficulty_label("Moderate") == "Moderate"
        assert ui_helpers.short_difficulty_label("N/A") == "N/A"


class TestGonogoSummary:
    def test_returns_compact_no_go_card(self):
        res_data = {
            "ride_window_planner": {
                "status": "Success",
                "planner_report": {
                    "verdict": "NO-GO",
                    "tactical_color": "RED",
                    "confidence_score": "22.9/100",
                    "best_window": "14:00 - 15:00",
                },
            }
        }
        summary = ui_helpers.gonogo_summary(res_data)
        assert summary is not None
        assert summary["verdict"] == "No-Go"
        assert summary["color"] == "#ef4444"
        assert summary["window_score"] == "22.9/100"
        assert summary["best_window"] == "14:00 - 15:00"

    def test_rebuilds_reason_for_reports_without_message(self):
        summary = ui_helpers.gonogo_summary(
            {
                "ride_window_planner": {
                    "status": "Success",
                    "metadata": {"surface_type": "dirt"},
                    "planner_report": {
                        "verdict": "NO-GO",
                        "tactical_color": "RED",
                        "confidence_score": "0.0/100",
                        "best_window": "06:00 - 07:00",
                        "environmental_briefing": {
                            "message": None,
                            "rain_avg": "88%",
                            "wind_max": "2 km/h",
                            "temp_avg": "13°C",
                            "mud_score_mm": 38.55,
                            "mud_available": True,
                        },
                    },
                }
            }
        )

        assert summary is not None
        assert summary["reason"].startswith("No-Go:")
        assert "rain probability averages 88%" in summary["reason"]
        assert "mud index is 38.55 mm" in summary["reason"]

    def test_prefers_the_stored_verdict_message(self):
        summary = ui_helpers.gonogo_summary(
            {
                "ride_window_planner": {
                    "status": "Success",
                    "planner_report": {
                        "verdict": "NO-GO",
                        "tactical_color": "RED",
                        "confidence_score": "0/100",
                        "best_window": "N/A",
                        "environmental_briefing": {
                            "message": "No safe daylight visibility for the requested duration."
                        },
                    },
                }
            }
        )

        assert summary is not None
        assert summary["reason"] == "No safe daylight visibility for the requested duration."

    def test_returns_none_without_report(self):
        assert ui_helpers.gonogo_summary({}) is None
        assert ui_helpers.gonogo_summary(None) is None

    def test_marks_unavailable_report(self):
        summary = ui_helpers.gonogo_summary({"ride_window_planner_error": "provider failed"})
        assert summary is not None
        assert summary["verdict"] == "Unavailable"
        assert summary["color"] == "#ef4444"
        assert summary["window_score"] == "report unavailable"
        assert summary["reason"]


class TestRenderScoreCard:
    def test_renders_balanced_markup_without_decision_line(self, monkeypatch):
        rendered: list[str] = []
        monkeypatch.setattr(ui_helpers.st, "markdown", lambda body, **_: rendered.append(body))

        ui_helpers.render_score_card(82, "Go", ["Hard route", "Support points nearby"])

        body = rendered[0]
        assert "Ride readiness score" in body
        assert "82/100" in body
        assert "Decision" not in body
        assert body.count("<div") == body.count("</div>")
        assert body.rstrip().endswith("</div>")
        assert '<div class="bs-badge safe">Hard route</div>' in body


class _DummyContext:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestWeatherTiles:
    def test_missing_condition_does_not_break_the_html_block(self, monkeypatch):
        bodies: list[str] = []
        monkeypatch.setattr(
            ui_helpers.st,
            "columns",
            lambda count: [_DummyContext() for _ in range(count)],
        )
        monkeypatch.setattr(ui_helpers.st, "markdown", lambda body, **_: bodies.append(body))

        ui_helpers.render_weather_tiles_native(
            [{"time": "06:00", "temp": 12, "app_temp": 12, "rain_prob": 0, "wind": 5}]
        )

        body = bodies[0]
        assert "\n\n" not in body
        assert body.count("<div") == body.count("</div>") == 4

    def test_present_condition_stays_inside_the_tile(self, monkeypatch):
        bodies: list[str] = []
        monkeypatch.setattr(
            ui_helpers.st,
            "columns",
            lambda count: [_DummyContext() for _ in range(count)],
        )
        monkeypatch.setattr(ui_helpers.st, "markdown", lambda body, **_: bodies.append(body))

        ui_helpers.render_weather_tiles_native(
            [
                {
                    "time": "06:00",
                    "temp": 12,
                    "app_temp": 12,
                    "rain_prob": 0,
                    "wind": 5,
                    "condition": "Light rain",
                }
            ]
        )

        body = bodies[0]
        assert "\n\n" not in body
        assert "Light rain<br/>" in body


class TestWindowScoreHelp:
    def test_popover_explains_formula_and_thresholds(self, monkeypatch):
        labels: list[tuple[str, dict]] = []
        bodies: list[str] = []
        captions: list[str] = []

        def fake_popover(label, **kwargs):
            labels.append((label, kwargs))
            return _DummyContext()

        monkeypatch.setattr(ui_helpers.st, "popover", fake_popover)
        monkeypatch.setattr(ui_helpers.st, "markdown", lambda body, **_: bodies.append(body))
        monkeypatch.setattr(ui_helpers.st, "caption", lambda body, **_: captions.append(body))

        ui_helpers.render_window_score_help(key="test_help")

        assert labels == [
            (
                "Window score",
                {
                    "type": "tertiary",
                    "icon": ":material/info:",
                    "help": "How BikeScout calculated this score",
                    "key": "test_help",
                },
            )
        ]
        text = bodies[0]
        assert "starts at 100" in text
        assert "Above 75" in text and "Above 40" in text
        assert "0.5 per percentage point" in text
        assert "NOT RECOMMENDED" in text
        assert any("mud analysis is unavailable" in caption for caption in captions)


class TestGonogoReportLabel:
    def test_detail_card_opens_popover_for_window_score(self, monkeypatch):
        rendered: list[str] = []
        captions: list[str] = []
        popover_labels: list[str] = []

        def fake_popover(label, **_):
            popover_labels.append(label)
            return _DummyContext()

        monkeypatch.setattr(ui_helpers.st, "popover", fake_popover)
        monkeypatch.setattr(ui_helpers.st, "container", lambda *_args, **_kwargs: _DummyContext())
        monkeypatch.setattr(ui_helpers.st, "markdown", lambda body, **_: rendered.append(body))
        monkeypatch.setattr(ui_helpers.st, "caption", lambda body, **_: captions.append(body))
        monkeypatch.setattr(ui_helpers, "metric_card", lambda *_, **__: None)
        monkeypatch.setattr(
            ui_helpers.st, "columns", lambda count: [_DummyContext() for _ in range(count)]
        )

        ui_helpers.render_gonogo_report(
            {
                "status": "Success",
                "planner_report": {
                    "verdict": "CAUTION",
                    "tactical_color": "YELLOW",
                    "confidence_score": "44.5/100",
                    "best_window": "14:00 - 15:00",
                },
            }
        )

        assert "Go/No-Go verdict" in rendered[0]
        assert "Window score:" not in rendered[0]
        assert "Window score" in popover_labels
        assert "rideable with care" in rendered[0]
        assert any("44.5/100" in caption and "14:00 - 15:00" in caption for caption in captions)

    def test_no_go_card_shows_the_reason(self, monkeypatch):
        rendered: list[str] = []

        monkeypatch.setattr(ui_helpers.st, "markdown", lambda body, **_: rendered.append(body))
        monkeypatch.setattr(ui_helpers.st, "caption", lambda *_, **__: None)
        monkeypatch.setattr(ui_helpers.st, "container", lambda *_args, **_kwargs: _DummyContext())
        monkeypatch.setattr(ui_helpers.st, "popover", lambda *_, **__: _DummyContext())
        monkeypatch.setattr(ui_helpers, "metric_card", lambda *_, **__: None)
        monkeypatch.setattr(
            ui_helpers.st, "columns", lambda count: [_DummyContext() for _ in range(count)]
        )

        ui_helpers.render_gonogo_report(
            {
                "status": "Success",
                "metadata": {"surface_type": "dirt"},
                "planner_report": {
                    "verdict": "NO-GO",
                    "tactical_color": "RED",
                    "confidence_score": "0.0/100",
                    "best_window": "06:00 - 07:00",
                    "environmental_briefing": {
                        "message": None,
                        "rain_avg": "88%",
                        "wind_max": "2 km/h",
                        "temp_avg": "13°C",
                        "mud_score_mm": 38.55,
                        "mud_available": True,
                    },
                },
            }
        )

        assert "No-Go" in rendered[0]
        assert "rain probability averages 88%" in rendered[0]
        assert "mud index is 38.55 mm" in rendered[0]


class TestSafetyStatusColor:
    def test_clear_uses_positive_token(self):
        assert ui_helpers.safety_status_color("CLEAR") == "#22c55e"

    def test_warning_and_unavailable_use_existing_warning_tokens(self):
        assert ui_helpers.safety_status_color("WATCH") == "#f59e0b"
        assert ui_helpers.safety_status_color("CAUTION") == "#f59e0b"
        assert ui_helpers.safety_status_color("NOT RECOMMENDED") == "#ef4444"
        assert ui_helpers.safety_status_color("UNAVAILABLE") == "#ef4444"

    def test_legacy_bracketed_status_is_still_coloured(self):
        assert ui_helpers.safety_status_color("[CLEAR]") == "#22c55e"
        assert ui_helpers.safety_status_color("[UNAVAILABLE]") == "#ef4444"


class TestWeatherStatusDetail:
    def test_clear_explains_that_no_threshold_was_exceeded(self):
        assert ui_helpers.weather_status_detail("CLEAR") == (
            "No weather threshold exceeded in the analyzed forecast"
        )

    def test_other_statuses_have_short_explanations(self):
        assert ui_helpers.weather_status_detail("WATCH") == (
            "Rain chance or wind above watch limits"
        )
        assert ui_helpers.weather_status_detail("CAUTION") == (
            "Rain amount or wind risk above caution limits"
        )
        assert ui_helpers.weather_status_detail("NOT RECOMMENDED") == (
            "Critical rain or wind limits exceeded"
        )
        assert ui_helpers.weather_status_detail("UNAVAILABLE") == (
            "No verified forecast data; no verdict inferred"
        )

    def test_unknown_status_falls_back_to_verdict_separation(self):
        assert ui_helpers.weather_status_detail("unknown") == (
            "Weather check only; see Go/No-Go verdict"
        )


class TestInjectGlobalStyles:
    def test_calls_markdown_with_html_and_unsafe_flag(self, monkeypatch):
        mock_markdown = MagicMock()
        monkeypatch.setattr(ui_helpers.st, "markdown", mock_markdown)

        ui_helpers.inject_global_styles()

        mock_markdown.assert_called_once()
        args, kwargs = mock_markdown.call_args

        assert "<style>" in args[0]
        assert "--bg:" in args[0]
        assert ".bs-hero" in args[0]
        assert "https://fonts.googleapis.com/css2?family=Inter" in args[0]
        assert kwargs["unsafe_allow_html"] is True


class TestRenderEmptyState:
    def test_renders_empty_state(self, monkeypatch):
        mock_markdown = MagicMock()
        monkeypatch.setattr(ui_helpers.st, "markdown", mock_markdown)

        ui_helpers.render_empty_state("No routes yet", "Start by selecting an area.")

        mock_markdown.assert_called_once()
        args, kwargs = mock_markdown.call_args
        html = args[0]

        assert '<div class="bs-empty">' in html
        assert "<strong>No routes yet</strong><br/>" in html
        assert "Start by selecting an area." in html
        assert kwargs["unsafe_allow_html"] is True


class TestTerrainClimbRows:
    def test_shows_start_and_summit_without_max_grade(self):
        rows = ui_helpers._terrain_climb_rows(
            {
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
                ]
            },
            {},
        )

        assert rows[0]["Start (m)"] == "1000.0"
        assert rows[0]["Summit (m)"] == "1120.0"
        assert "Max grade" not in rows[0]


class TestNormalizeTireSetup:
    def test_normalizes_structured_model(self):
        from bikescout.schemas import TireSetupRecommendation

        setup = TireSetupRecommendation(
            wheel_label='29"',
            tire_width_mm=58,
            rim_internal_width_mm=25,
            casing_type="trail",
            tubeless=True,
            knob_choice="All-Terrain / Trail",
            psi_front=19.9,
            psi_rear=25.4,
            bar_front=1.37,
            bar_rear=1.75,
            strategy="Compliance",
            load_split={"front": 0.4, "rear": 0.6},
            confidence="low",
            model_basis="Heuristic model",
            tactical_display='29" wheels | F: 19.9 PSI | R: 25.4 PSI',
        )

        result = ui_helpers.normalize_tire_setup(setup)

        assert result["psi_front"] == 19.9
        assert result["psi_rear"] == 25.4
        assert result["strategy"] == "Compliance"

    def test_normalizes_legacy_display_string(self):
        legacy = (
            40,
            "700c wheels | F: 22 PSI | R: 25 PSI (1.52/1.72 Bar) [Mud Flotation Setup]",
        )

        result = ui_helpers.normalize_tire_setup(legacy)

        assert result["wheel_label"] == "700c"
        assert result["tire_width_mm"] == 40
        assert result["psi_front"] == 22.0
        assert result["psi_rear"] == 25.0
        assert result["strategy"] == "Mud Flotation"

    def test_empty_payload_returns_defaults(self):
        result = ui_helpers.normalize_tire_setup([])

        assert result["psi_front"] is None
        assert result["strategy"] == "Standard"
        assert result["advice"] == []


class TestNutritionNote:
    def test_combines_basis_confidence_and_uncertainty(self):
        note = ui_helpers._nutrition_note(
            {
                "data_basis": "Fluid target is a population estimate.",
                "estimate_confidence": "low",
                "uncertainty_note": "Validate with a timed weigh-in.",
            }
        )
        assert note == (
            "Fluid target is a population estimate. Confidence: low. "
            "Validate with a timed weigh-in."
        )

    def test_returns_none_when_provenance_is_missing(self):
        assert ui_helpers._nutrition_note({}) is None


class TestAltimetryCaption:
    def test_combines_source_and_uncertainty(self):
        caption = ui_helpers._altimetry_caption(
            {
                "elevation_source": "Elevation data: ORS-compatible routing (HeiGIT)",
                "elevation_samples_total": 42,
                "elevation_samples_interpolated": 3,
            }
        )

        assert caption == (
            "Elevation data: ORS-compatible routing (HeiGIT) "
            "3 of 42 elevation samples estimated from neighbours."
        )

    def test_omits_uncertainty_when_no_samples_are_estimated(self):
        caption = ui_helpers._altimetry_caption(
            {
                "elevation_source": "Elevation data: ORS-compatible routing (HeiGIT)",
                "elevation_samples_total": 42,
                "elevation_samples_interpolated": 0,
            }
        )

        assert caption == "Elevation data: ORS-compatible routing (HeiGIT)"

    def test_returns_none_when_provenance_is_missing(self):
        assert ui_helpers._altimetry_caption({}) is None


class TestProvenanceCaptions:
    def test_weather_caption_uses_window_and_basis(self):
        caption = ui_helpers._weather_basis_caption(
            {
                "weather_window": {"start": 9, "end": 12, "basis": "duration_aware"},
                "max_temp_detected": "18.0°C",
                "day_temp_max": "22.0°C",
                "max_temp_basis": "ride_window",
            }
        )

        assert caption == (
            "Ride window 09:00–12:00 (duration_aware) · Peak 18.0°C in window · "
            "Full-day peak 22.0°C · Basis: ride_window"
        )

    def test_weather_caption_ignores_na_temperatures(self):
        caption = ui_helpers._weather_basis_caption(
            {"max_temp_detected": "N/A", "day_temp_max": "N/A", "max_temp_basis": "unavailable"}
        )

        assert caption == "Basis: unavailable"

    def test_reference_caption_reports_window_range_and_rain(self):
        caption = ui_helpers._reference_conditions_caption(
            {
                "window_temp_min": 11.2,
                "window_temp_max": 18.4,
                "day_temp_max": 22.0,
                "window_rain_total_mm": 1.5,
                "temperature_basis": "ride_window",
            }
        )

        assert caption == (
            "Ride window 11.2–18.4 °C · Full-day peak 22.0 °C · "
            "Ride window rain 1.5 mm · Basis: ride_window"
        )


class TestStructuredWarningRibbon:
    def test_structured_warnings_win_and_are_deduplicated(self):
        structured = [
            {
                "code": "weather_fetch_failed",
                "message": "Weather skipped",
                "source": "weather",
                "severity": "error",
            },
            {
                "code": "mud_preanalysis_failed",
                "message": "Mud skipped",
                "source": "mud",
                "severity": "warning",
            },
            {"code": "duplicate", "message": "Weather skipped", "source": "weather"},
        ]

        result = ui_helpers.build_warning_ribbon(
            {"ascent_m": 2000},
            {"safety_advice": {"wind_risk_score": 8}},
            {},
            structured,
        )

        assert result[0] == ("Weather skipped", "#ef4444")
        assert ("Mud skipped", "#f59e0b") in result
        assert ("High wind exposure", "#f59e0b") in result
        assert ("Major climbing load", "#fb7185") in result
        assert [message for message, _ in result].count("Weather skipped") == 1

    def test_ribbon_caps_chips_at_five(self):
        structured = [
            {"message": f"Advisory {index}", "source": "scouting", "code": "c"}
            for index in range(7)
        ]

        result = ui_helpers.build_warning_ribbon({}, {}, {}, structured)

        assert len(result) == 5

    def test_legacy_call_without_structured_warnings_is_unchanged(self):
        result = ui_helpers.build_warning_ribbon(
            {},
            {"safety_advice": {"wind_risk_score": 7}},
            {},
        )

        assert result[0] == ("High wind exposure", "#f59e0b")


class TestMissionTagRendering:
    def test_date_box_renders_bordered_box(self, monkeypatch):
        rendered: list[str] = []
        monkeypatch.setattr(
            ui_helpers.st, "markdown", lambda value, **kwargs: rendered.append(value)
        )

        ui_helpers.render_analysis_date_box("2026-11-28")

        assert len(rendered) == 1
        assert "bs-date-box" in rendered[0]
        assert "Analysis date" in rendered[0]
        assert "2026-11-28" in rendered[0]

    def test_date_box_skips_missing_date(self, monkeypatch):
        rendered: list[str] = []
        monkeypatch.setattr(
            ui_helpers.st, "markdown", lambda value, **kwargs: rendered.append(value)
        )

        ui_helpers.render_analysis_date_box(None)

        assert rendered == []

    def test_all_tags_share_one_chip_class_and_row(self, monkeypatch):
        rendered: list[str] = []
        monkeypatch.setattr(
            ui_helpers.st, "markdown", lambda value, **kwargs: rendered.append(value)
        )

        ui_helpers.render_mission_tags(
            "ADVENTURE",
            "#f59e0b",
            [("High mud risk", "#8b5cf6"), ("Limited support coverage", "#38bdf8")],
        )

        assert len(rendered) == 1
        html = rendered[0]
        assert "bs-tag-row" in html
        assert html.count("bs-tag-chip") == 3
        assert "bs-intensity" not in html
        assert "bs-warning" not in html
        assert "ADVENTURE" in html
        assert "High mud risk" in html
        assert "Limited support coverage" in html

    def test_tag_text_is_escaped(self, monkeypatch):
        rendered: list[str] = []
        monkeypatch.setattr(
            ui_helpers.st, "markdown", lambda value, **kwargs: rendered.append(value)
        )

        ui_helpers.render_mission_tags("<script>alert(1)</script>", "#f59e0b", [])

        assert "&lt;script&gt;" in rendered[0]
        assert "<script>" not in rendered[0]
