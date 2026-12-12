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

import json

import pytest

from bikescout.app_helpers import (
    apply_text_overrides,
    build_mission_snapshot,
    clamp_complexity,
    difficulty_to_waypoints,
    ext_cast,
    extract_bike_type_from_text,
    extract_complexity_from_text,
    extract_fitness_level_from_text,
    extract_location_hint,
    extract_point_to_point,
    extract_prefer_offroad_from_text,
    extract_weather_window_from_text,
    normalize_bike_type,
    normalize_weather_window,
    normalize_tire_size,
    parse_llm_json,
    resolve_location_query,
    resolve_profile,
    resolve_route_mode,
    summarize_mission,
    wants_overlay,
)


class TestExtCast:
    def test_returns_default_for_empty_values(self):
        assert ext_cast(None, int, 99) == 99
        assert ext_cast("", int, 99) == 99
        assert ext_cast("None", int, 99) == 99
        assert ext_cast("null", int, 99) == 99

    def test_casts_numeric_strings(self):
        assert ext_cast("42", int, 0) == 42
        assert ext_cast("42.9", int, 0) == 42
        assert ext_cast("12.5", float, 0.0) == 12.5

    def test_extracts_numbers_from_text(self):
        assert ext_cast("distance: 12.5 km", float, 0.0) == 12.5
        assert ext_cast("about -7 meters", int, 0) == -7

    def test_returns_default_when_number_missing(self):
        assert ext_cast("abc", int, 5) == 5
        assert ext_cast("abc", float, 5.5) == 5.5

    def test_casts_bool_values(self):
        assert ext_cast("true", bool, False) is True
        assert ext_cast("YES", bool, False) is True
        assert ext_cast("0", bool, True) is False
        assert ext_cast(1, bool, False) is True
        assert ext_cast(0, bool, True) is False

    def test_returns_default_on_invalid_cast(self):
        assert ext_cast([], int, 3) == 3


class TestExtractLocationHint:
    def test_returns_none_for_empty_text(self):
        assert extract_location_hint("") is None
        assert extract_location_hint(None) is None

    def test_extracts_near_location(self):
        assert extract_location_hint("Find trails near Boulder") == "Boulder"

    def test_extracts_in_location(self):
        assert extract_location_hint("Best routes in Finale Ligure") == "Finale Ligure"

    def test_extracts_italian_location_pattern(self):
        assert extract_location_hint("Percorsi vicino a Trento") == "Trento"
        assert extract_location_hint("Giri intorno a Verona") == "Verona"

    def test_stops_on_im_add_with(self):
        assert extract_location_hint("Find routes near Turin I'm beginner") == "Turin"
        assert extract_location_hint("Find routes near Milan add climbs") == "Milan"
        assert extract_location_hint("Find routes near Rome with waterfalls") == "Rome"

    def test_keeps_country_qualifier_after_comma(self):
        assert (
            extract_location_hint(
                "25 km enduro ride near Queenstown, New Zealand with hard climbs, "
                "weather, mud analysis and GPX."
            )
            == "Queenstown, New Zealand"
        )
        assert extract_location_hint("Find trails near Boulder, Colorado") == ("Boulder, Colorado")

    def test_keeps_at_most_three_comma_parts(self):
        assert extract_location_hint("Ride near Finale Ligure, SV, Italy, extra") == (
            "Finale Ligure, SV, Italy"
        )

    def test_drops_comma_clauses_that_are_not_place_qualifiers(self):
        assert extract_location_hint("I'm in Boulder, Colorado, looking for a 30 km ride") == (
            "Boulder, Colorado"
        )
        assert extract_location_hint("Plan a ride in Boulder, Colorado, 30 km, hard") == (
            "Boulder, Colorado"
        )
        assert extract_location_hint("Percorsi vicino a Trento, Italia, con salite") == (
            "Trento, Italia"
        )

    def test_keeps_multiword_place_with_conjunction(self):
        assert extract_location_hint("ride near Brighton and Hove") == ("Brighton and Hove")
        assert extract_location_hint("ride near Con Son, Vietnam") == "Con Son, Vietnam"

    def test_returns_none_for_too_short_hint(self):
        assert extract_location_hint("in a") is None

    def test_extracts_italian_locality_after_a_venue(self):
        assert (
            extract_location_hint(
                "Vorrei una ride partendo dal ristorante La Foresta a Rocca di papa"
            )
            == "Rocca di papa"
        )

    def test_drops_italian_request_clause_after_location(self):
        assert extract_location_hint("Giro a Finale Ligure con salite") == "Finale Ligure"

    def test_does_not_treat_lowercase_a_clause_as_location(self):
        assert extract_location_hint("add a climb to my loop") is None
        assert extract_location_hint("plan a 40 km ride") is None

    def test_keeps_street_numbers_in_address_hints(self):
        assert extract_location_hint("parto da Via Roma 10, Trento") == "Via Roma 10, Trento"


class TestResolveLocationQuery:
    def test_prefers_full_text_hint_over_truncated_llm_argument(self, monkeypatch):
        monkeypatch.setattr(
            "bikescout.app_helpers.st.session_state",
            {"last_location_query": None, "mission_context": {}},
        )
        args = {"location_name": "Queenstown"}
        query = resolve_location_query(
            args,
            "25 km enduro ride near Queenstown, New Zealand with hard climbs",
        )
        assert query == "Queenstown, New Zealand"

    def test_keeps_llm_argument_when_text_hint_is_not_more_specific(self, monkeypatch):
        monkeypatch.setattr(
            "bikescout.app_helpers.st.session_state",
            {"last_location_query": None, "mission_context": {}},
        )
        args = {"location_name": "Queenstown, New Zealand"}
        query = resolve_location_query(args, "ride near Queenstown")
        assert query == "Queenstown, New Zealand"

    def test_falls_back_to_session_when_text_has_no_hint(self, monkeypatch):
        monkeypatch.setattr(
            "bikescout.app_helpers.st.session_state",
            {"last_location_query": "Finale Ligure", "mission_context": {}},
        )
        assert resolve_location_query({}, "plan a 40 km loop") == "Finale Ligure"

    def test_text_hint_wins_over_stale_session_location(self, monkeypatch):
        monkeypatch.setattr(
            "bikescout.app_helpers.st.session_state",
            {"last_location_query": "Finale Ligure", "mission_context": {}},
        )
        assert resolve_location_query({}, "ride near Queenstown, New Zealand") == (
            "Queenstown, New Zealand"
        )

    def test_merges_venue_argument_with_locality_from_text(self, monkeypatch):
        monkeypatch.setattr(
            "bikescout.app_helpers.st.session_state",
            {"last_location_query": None, "mission_context": {}},
        )
        args = {"location_name": "La Foresta Restaurant"}
        assert (
            resolve_location_query(
                args,
                "Vorrei una ride partendo dal ristorante La Foresta a Rocca di papa",
            )
            == "La Foresta Restaurant, Rocca di papa"
        )

    def test_merges_truncated_venue_with_locality_from_text(self, monkeypatch):
        monkeypatch.setattr(
            "bikescout.app_helpers.st.session_state",
            {"last_location_query": None, "mission_context": {}},
        )
        args = {"location_name": "La Foresta"}
        assert (
            resolve_location_query(
                args,
                "Vorrei una ride partendo dal ristorante La Foresta a Rocca di papa",
            )
            == "La Foresta, Rocca di papa"
        )

    def test_new_text_location_wins_when_argument_is_not_in_prompt(self, monkeypatch):
        monkeypatch.setattr(
            "bikescout.app_helpers.st.session_state",
            {"last_location_query": None, "mission_context": {}},
        )
        args = {"location_name": "Rocca di Papa"}
        assert resolve_location_query(args, "spostiamo la partenza a Trento") == "Trento"

    def test_point_to_point_uses_start_and_ignores_destination_hint(self, monkeypatch):
        monkeypatch.setattr(
            "bikescout.app_helpers.st.session_state",
            {"last_location_query": None, "mission_context": {}},
        )
        assert resolve_location_query({"location_name": "Torino"}, "da Torino a Cuneo") == (
            "Torino"
        )


class TestExtractPointToPoint:
    def test_returns_none_for_empty_input(self):
        assert extract_point_to_point("") is None

    def test_extracts_from_to_pattern(self):
        assert extract_point_to_point("from Milan to Bergamo") == ("Milan", "Bergamo")

    def test_extracts_italian_da_a_pattern(self):
        assert extract_point_to_point("da Torino a Cuneo") == ("Torino", "Cuneo")

    def test_extracts_arrow_pattern(self):
        assert extract_point_to_point("Genova -> Savona") == ("Genova", "Savona")

    def test_stops_on_with_and_comma(self):
        assert extract_point_to_point("from Como to Lecco with coffee stop") == ("Como", "Lecco")
        assert extract_point_to_point("from Pisa to Lucca, easy ride") == ("Pisa", "Lucca")

    def test_returns_none_for_invalid_values(self):
        assert extract_point_to_point("x -> y") is None


class TestResolveRouteMode:
    def test_uses_explicit_point_to_point_mode(self):
        assert resolve_route_mode({"route_mode": "point_to_point"}, "anything") == "point_to_point"
        assert resolve_route_mode({"route_mode": "a_to_b"}, "anything") == "point_to_point"
        assert resolve_route_mode({"route_mode": "a-b"}, "anything") == "point_to_point"

    def test_detects_point_to_point_from_user_input(self):
        assert resolve_route_mode({}, "from Como to Lecco") == "point_to_point"

    def test_defaults_to_round_trip(self):
        assert resolve_route_mode({}, "loop ride near Como") == "round_trip"


class TestNormalizeBikeType:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("electric", ("e-mtb", True)),
            ("e-mtb", ("e-mtb", True)),
            ("emtb", ("e-mtb", True)),
            ("ebike", ("e-mtb", True)),
            ("road bike", ("road", False)),
            ("gravel", ("gravel", False)),
            ("enduro", ("enduro", False)),
            ("downhill", ("enduro", False)),
            ("other", ("mtb", False)),
            (None, ("mtb", False)),
        ],
    )
    def test_normalize_bike_type(self, raw, expected):
        assert normalize_bike_type(raw) == expected


class TestNormalizeTireSize:
    @pytest.mark.parametrize(
        "raw,bike_type,expected",
        [
            ("28", "road", "700c"),
            ("28c", "road", "700c"),
            ("32c", "road", "32"),
            ("700c", "road", "700c"),
            ("29er", "mtb", "29"),
            ("29in", "mtb", "29"),
            ("27,5", "mtb", "27.5"),
            ("650b", "gravel", "650b"),
            ("32", "road", "32"),
        ],
    )
    def test_known_aliases(self, raw, bike_type, expected):
        assert normalize_tire_size(raw, bike_type) == expected

    def test_defaults_for_road(self):
        assert normalize_tire_size(None, "road") == "700c"

    def test_defaults_for_gravel(self):
        assert normalize_tire_size(None, "gravel") == "700c"

    def test_defaults_for_mtb_family(self):
        assert normalize_tire_size(None, "mtb") == "29"
        assert normalize_tire_size(None, "enduro") == "29"
        assert normalize_tire_size(None, "e-mtb") == "29"

    def test_unknown_bike_type_falls_back_to_29(self):
        assert normalize_tire_size("unknown", "city") == "29"


class TestResolveProfile:
    @pytest.mark.parametrize(
        "bike,expected",
        [
            ("mtb", "cycling-mountain"),
            ("enduro", "cycling-mountain"),
            ("downhill", "cycling-mountain"),
            ("gravel", "cycling-mountain"),
            ("road", "cycling-road"),
            ("e-mtb", "cycling-electric"),
            ("other", "cycling-regular"),
        ],
    )
    def test_resolve_profile(self, bike, expected):
        assert resolve_profile(bike) == expected


class TestWantsOverlay:
    def test_returns_true_when_llm_value_true(self):
        assert wants_overlay("anything", True, ("map",)) is True

    def test_matches_keywords_in_user_input(self):
        assert wants_overlay("show map overlay please", None, ("overlay", "map")) is True

    def test_falls_back_to_bool_llm_value(self):
        assert wants_overlay("", 1, ("overlay",)) is True
        assert wants_overlay("", 0, ("overlay",)) is False

    def test_returns_false_when_no_match(self):
        assert wants_overlay("hello world", None, ("overlay", "map")) is False


class TestClampComplexity:
    def test_returns_default_for_invalid_values(self):
        assert clamp_complexity(None) == 3
        assert clamp_complexity("abc") == 3

    def test_clamps_to_range(self):
        assert clamp_complexity(0) == 1
        assert clamp_complexity(1) == 1
        assert clamp_complexity(3) == 3
        assert clamp_complexity(5) == 5
        assert clamp_complexity(9) == 5


class TestDifficultyToWaypoints:
    @pytest.mark.parametrize(
        ("difficulty", "expected"),
        [(1, 3), (2, 3), (3, 3), (4, 4), (5, 5), (9, 5), (-1, 3), ("bad", 3)],
    )
    def test_maps_difficulty_to_valid_waypoint_counts(self, difficulty, expected):
        assert difficulty_to_waypoints(difficulty) == expected

    def test_never_produces_invalid_waypoint_count(self):
        assert all(3 <= difficulty_to_waypoints(value) <= 10 for value in range(-5, 15))


class TestWeatherWindowHelpers:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("weather window 9-12 near Trento", (9, 12)),
            ("ride window 08:00–13:30", (8, 13)),
            ("from 8am to 1pm", (8, 13)),
            ("between 21:00 and 23:00", (21, 23)),
            ("an easy loop, no time mentioned", (None, None)),
            ("morning ride near Bolzano", (None, None)),
        ],
    )
    def test_extracts_only_explicit_ranges(self, text, expected):
        assert extract_weather_window_from_text(text) == expected

    @pytest.mark.parametrize(
        ("start", "end", "expected"),
        [
            (None, None, (None, None)),
            ("09:00", "12", (9, 12)),
            (-3, 27, (0, 23)),
            (14, 11, (14, 14)),
            (8, None, (8, None)),
        ],
    )
    def test_normalizes_bounds(self, start, end, expected):
        assert normalize_weather_window(start, end) == expected

    def test_text_override_wins_and_normalizes(self):
        result = apply_text_overrides(
            {"weather_window_start_hour": 15, "weather_window_end_hour": 18},
            "ride window 08:00-12:00",
        )

        assert result["weather_window_start_hour"] == 8
        assert result["weather_window_end_hour"] == 12

    def test_snapshot_preserves_ride_window(self):
        ctx = build_mission_snapshot(
            location_name="Trento",
            lat=46.07,
            lon=11.12,
            args={
                "bike_type": "mtb",
                "tire_size": "29",
                "weather_window_start_hour": 8,
                "weather_window_end_hour": 12,
            },
            distance_km=30,
        )

        assert ctx["weather_window_start_hour"] == 8
        assert ctx["weather_window_end_hour"] == 12


class TestBuildMissionSnapshot:
    def test_builds_round_trip_snapshot(self):
        ctx = build_mission_snapshot(
            location_name="Brescia",
            lat=45.54,
            lon=10.22,
            args={"bike_type": "mtb", "tire_size": "29"},
            distance_km=35.5,
        )

        assert ctx["route_mode"] == "round_trip"
        assert ctx["location_name"] == "Brescia"
        assert ctx["latitude"] == 45.54
        assert ctx["longitude"] == 10.22
        assert ctx["distance_km"] == 35.5
        assert ctx["bike_type"] == "mtb"
        assert ctx["tire_size"] == "29"
        assert ctx["tire_width_mm"] is None
        assert ctx["rim_internal_width_mm"] is None
        assert ctx["casing_type"] is None
        assert ctx["tubeless"] is None
        assert ctx["destination_name"] is None
        assert ctx["dest_latitude"] is None
        assert ctx["dest_longitude"] is None

    def test_builds_point_to_point_snapshot(self):
        ctx = build_mission_snapshot(
            location_name="Trento",
            lat=46.07,
            lon=11.12,
            args={"bike_type": "road", "tire_size": "700c"},
            distance_km=80,
            route_mode="point_to_point",
            destination_name="Bolzano",
            dest_lat=46.50,
            dest_lon=11.35,
        )

        assert ctx["route_mode"] == "point_to_point"
        assert ctx["destination_name"] == "Bolzano"
        assert ctx["dest_latitude"] == 46.50
        assert ctx["dest_longitude"] == 11.35


class TestTextIntentOverrides:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("a 29-inch wheel bike", "mtb"),
            ('29" wheels please', "mtb"),
            ("29er loop", "mtb"),
            ("27,5 pollici", "mtb"),
            ("650b trail ride", "mtb"),
            ("road bike near Rome", "road"),
            ("bici da corsa", "road"),
            ("gravel adventure", "gravel"),
            ("enduro mission", "enduro"),
            ("e-bike tour", "e-mtb"),
            ("nothing useful here", None),
        ],
    )
    def test_bike_type_from_text(self, text, expected):
        assert extract_bike_type_from_text(text) == expected

    def test_explicit_discipline_wins_over_wheel_size(self):
        assert extract_bike_type_from_text("29-inch road bike") == "road"

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("very hard ride", 5),
            ("an extreme mission", 5),
            ("difficilissima", 5),
            ("hard loop", 4),
            ("difficile", 4),
            ("moderate ride", 3),
            ("easy spin", 2),
            ("hardtail mtb", None),
            ("no difficulty mentioned", None),
        ],
    )
    def test_complexity_from_text(self, text, expected):
        assert extract_complexity_from_text(text) == expected

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("I am a pro rider", "pro"),
            ("sono un agonista", "pro"),
            ("advanced level please", "pro"),
            ("beginner friendly loop", "beginner"),
            ("sono principiante", "beginner"),
            ("intermediate pace", "intermediate"),
            ("no fitness mentioned", None),
        ],
    )
    def test_fitness_level_from_text(self, text, expected):
        assert extract_fitness_level_from_text(text) == expected

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("mostly singletrack MTB trails", True),
            ("off-road ride, avoid paved roads", True),
            ("dirt trails and no asphalt", True),
            ("percorso fuoristrada sui sentieri", True),
            ("quiet country roads", False),
        ],
    )
    def test_prefer_offroad_from_text(self, text, expected):
        assert extract_prefer_offroad_from_text(text) is expected

    def test_overrides_offroad_routing_preferences(self):
        result = apply_text_overrides(
            {"bike_type": "road", "priority_mode": "distance_first", "distance": 35},
            "35 km mostly singletrack MTB trails",
        )

        assert result["avoid_urban"] is True
        assert result["prefer_rural"] is True
        assert result["priority_mode"] == "ride_character_first"
        assert result["distance"] == 35

    def test_overrides_only_explicit_intent(self):
        args = {"bike_type": "road", "complexity": 3, "is_ebike": False}
        result = apply_text_overrides(args, "35 km near Albano, very hard, 29-inch wheel bike")

        assert result == {
            "bike_type": "mtb",
            "complexity": 5,
            "is_ebike": False,
        }
        assert args == {"bike_type": "road", "complexity": 3, "is_ebike": False}

    def test_overrides_ebike_and_leaves_other_args_untouched(self):
        result = apply_text_overrides(
            {"bike_type": "mtb", "distance": 40, "complexity": 3},
            "e-bike loop, hard",
        )

        assert result["bike_type"] == "e-mtb"
        assert result["is_ebike"] is True
        assert result["complexity"] == 4
        assert result["distance"] == 40


class TestSummarizeMission:
    def test_returns_no_active_mission_without_context(self):
        assert summarize_mission({}) == "No active mission"
        assert summarize_mission({"location_name": None}) == "No active mission"

    def test_summarizes_point_to_point(self):
        ctx = {
            "route_mode": "point_to_point",
            "location_name": "Milan",
            "destination_name": "Pavia",
            "bike_type": "road",
        }
        assert summarize_mission(ctx) == "Milan → Pavia · road"

    def test_summarizes_round_trip(self):
        ctx = {
            "route_mode": "round_trip",
            "location_name": "Como",
            "distance_km": 45,
            "bike_type": "gravel",
        }
        assert summarize_mission(ctx) == "Como · 45 km · gravel"


class TestParseLlmJson:
    def test_parses_a_clean_object(self):
        assert parse_llm_json('{"briefing": "ok", "can_execute": false}') == {
            "briefing": "ok",
            "can_execute": False,
        }

    def test_ignores_trailing_text_after_the_object(self):
        raw = '{"briefing": "ok", "can_execute": false}\n\nLet me know if you need anything else.'
        assert parse_llm_json(raw)["briefing"] == "ok"

    def test_ignores_a_second_trailing_object(self):
        raw = '{"briefing": "first"}\n{"briefing": "second"}'
        assert parse_llm_json(raw) == {"briefing": "first"}

    def test_strips_a_markdown_fence(self):
        raw = '```json\n{"briefing": "fenced"}\n```'
        assert parse_llm_json(raw) == {"briefing": "fenced"}

    def test_finds_the_object_after_a_preamble(self):
        raw = 'Here is the plan:\n{"briefing": "ready"}\nHave a good ride.'
        assert parse_llm_json(raw) == {"briefing": "ready"}

    def test_keeps_braces_inside_strings(self):
        raw = '{"briefing": "Use {weather} and } carefully"} trailing'
        assert parse_llm_json(raw)["briefing"] == "Use {weather} and } carefully"

    def test_raises_when_no_object_is_present(self):
        with pytest.raises(json.JSONDecodeError, match="No JSON object"):
            parse_llm_json("I cannot help with that request.")

    def test_raises_on_empty_response(self):
        with pytest.raises(json.JSONDecodeError, match="Empty LLM response"):
            parse_llm_json("   ")
