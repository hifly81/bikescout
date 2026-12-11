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
import logging
import os
import random
import re
from typing import Any, Literal, cast

import streamlit as st

import bikescout.mcp_server as mcp_server_module
from bikescout.app_diagnostics import log_advisories, log_payload
from bikescout.auth import authenticate, create_user
from bikescout.app_helpers import (
    append_mission_summary,
    apply_text_overrides,
    clamp_complexity,
    difficulty_to_waypoints,
    ext_cast,
    extract_avoid_urban_from_text,
    extract_bike_type_from_text,
    extract_complexity_from_text,
    extract_direction_bias_from_text,
    extract_distance_flex_from_text,
    extract_distance_km_from_text,
    extract_fitness_level_from_text,
    extract_location_hint,
    extract_point_to_point,
    extract_prefer_rural_from_text,
    get_default_analysis_date,
    get_max_analysis_date,
    init_session_state,
    normalize_bike_type,
    normalize_direction_bias,
    normalize_tire_size,
    normalize_weather_window,
    parse_analysis_date_or_error,
    resolve_location_query,
    resolve_profile,
    resolve_route_mode,
    setup_args_from_request,
    update_mission_context,
    wants_overlay,
)
from bikescout.app_llm import (
    REMOTE_PROVIDERS,
    LlamaChatModel,
    RemoteChatModel,
    generate_tactical_response,
    get_local_model_path,
    load_llm,
    load_remote_llm,
)
from bikescout.app_observability import (
    TurnTrace,
    get_or_create_session_id,
    sanitize,
    score_ride_feedback,
    turn_trace,
)
from bikescout.app_ui_helpers import (
    _reference_conditions_caption,
    inject_component_styles,
    inject_global_styles,
    metric_card,
    render_empty_state,
    render_rider_knowledge_panel,
    render_route_results,
    render_rider_profile_fields,
    reset_climb_profile_state,
    render_sidebar,
    section_intro,
)
from bikescout.mcp_server import (
    analyze_gpx_track,
    geocode_location,
    ride_window_planner,
    trail_scout_simple,
)
from bikescout.ride_log import (
    BATTERY_FIT_OPTIONS,
    CONDITION_OPTIONS,
    DISTANCE_FIT_OPTIONS,
    EFFORT_OPTIONS,
    FUELING_OPTIONS,
    MUD_ACTUAL_OPTIONS,
    ROUTE_FIT_OPTIONS,
    delete_ride,
    export_rides,
    get_feedback,
    get_ride,
    get_ride_export,
    list_rides,
    mark_scores_synced,
    save_feedback,
    save_ride,
)
from bikescout.tools.bike_setup import (
    default_casing_type,
    default_rim_internal_width_mm,
    default_tire_width_mm,
)
from bikescout.user_knowledge import (
    apply_mud_ground_truth,
    compute_user_knowledge,
    set_active_knowledge_user,
    set_active_knowledge_zone,
    zone_key,
)


st.set_page_config(
    page_title="BikeScout",
    page_icon="🚴",
    layout="wide",
    initial_sidebar_state="expanded",
)


ORS_KEY_REQUIRED_MESSAGE = "OpenRouteService key is not set. Add it in the sidebar or set ORS_API_KEY in the local .env file."

logger = logging.getLogger(__name__)

_USER_SCOPED_SESSION_KEYS = (
    "messages",
    "mission_context",
    "mission_history",
    "last_location_query",
    "last_raw_distance",
    "pending_tab_redirect",
    "pending_chat_prompt",
    "pending_chat_hidden",
    "pending_plan_request",
    "langfuse_session_id",
    "rider_profile",
    "ride_log_selector",
    "ride_log_export_all",
    "ride_log_notice",
    "ride_log_action_error",
)


def _current_user() -> dict[str, Any] | None:
    """Return the authenticated account stored in session state, if any."""
    user = st.session_state.get("auth_user")
    if isinstance(user, dict) and int(user.get("id") or 0) > 0:
        return user
    return None


def _current_user_id() -> int:
    """Return the authenticated account id, or 0 when no one is signed in."""
    user = _current_user()
    return int(user["id"]) if user is not None else 0


def _render_auth_screen() -> None:
    """Render the local sign-in and account-creation forms."""
    st.markdown("## BikeScout")
    st.caption(
        "Local account. Credentials and ride history stay on this machine in the Ride Log database."
    )
    sign_in_tab, create_tab = st.tabs(["Sign in", "Create account"])

    with sign_in_tab:
        with st.form("auth_sign_in_form"):
            username = st.text_input("Username", key="auth_sign_in_username")
            password = st.text_input("Password", type="password", key="auth_sign_in_password")
            submitted = st.form_submit_button("Sign in", type="primary")
        if submitted:
            user = authenticate(username, password)
            if user is None:
                st.error("Invalid username or password.")
            else:
                st.session_state["auth_user"] = user
                st.rerun()

    with create_tab:
        st.caption(
            "Creating the first account on this device removes rides saved before accounts existed."
        )
        with st.form("auth_create_account_form"):
            username = st.text_input(
                "Username",
                key="auth_create_username",
                help="3-32 characters: letters, numbers, dot, dash or underscore.",
            )
            password = st.text_input(
                "Password",
                type="password",
                key="auth_create_password",
                help="At least 8 characters.",
            )
            confirm = st.text_input("Confirm password", type="password", key="auth_create_confirm")
            submitted = st.form_submit_button("Create account", type="primary")
        if submitted:
            if password != confirm:
                st.error("Passwords do not match.")
            else:
                try:
                    user = create_user(username, password)
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["auth_user"] = user
                    st.rerun()


def _require_auth() -> dict[str, Any]:
    """Stop the app at the sign-in screen until a local account is active."""
    user = _current_user()
    if user is not None:
        set_active_knowledge_user(int(user["id"]))
        return user
    set_active_knowledge_user(None)
    _render_auth_screen()
    st.stop()
    raise RuntimeError("Authentication is required")


def _sign_out() -> None:
    """Clear the active account and every user-scoped session key."""
    for raw_key in list(st.session_state.keys()):
        key = str(raw_key)
        if (
            key == "auth_user"
            or key in _USER_SCOPED_SESSION_KEYS
            or key.startswith(("auth_", "ride_feedback_", "ride_log_", "rider_profile_"))
        ):
            st.session_state.pop(key, None)
    st.session_state["auth_user"] = None
    st.rerun()


def _gonogo_surface_for_bike(
    bike_type: str,
) -> Literal["dirt", "gravel", "asphalt", "sand", "clay"]:
    if bike_type == "road":
        return "asphalt"
    if bike_type == "gravel":
        return "gravel"
    return "dirt"


def _sync_ors_api_key_from_ui() -> str:
    """Mirror the sidebar key to the environment and the MCP routing module."""
    key = str(st.session_state.get("ors_api_key") or "").strip()
    mcp_server_module.ORS_API_KEY = key or None
    if key:
        os.environ["ORS_API_KEY"] = key
    else:
        os.environ.pop("ORS_API_KEY", None)
    return key


def _ors_api_key_available() -> bool:
    """Return whether the effective routing key is configured."""
    return bool(str(st.session_state.get("ors_api_key") or "").strip()) or bool(
        mcp_server_module.ORS_API_KEY
    )


def _verdict_from_result(result: dict[str, Any]) -> str | None:
    """Return the Go/No-Go verdict embedded in a mission result, if present."""
    gonogo = result.get("ride_window_planner")
    planner = gonogo.get("planner_report") if isinstance(gonogo, dict) else None
    verdict = planner.get("verdict") if isinstance(planner, dict) else None
    return str(verdict) if verdict else None


def _persist_ride(
    *,
    prompt: str,
    briefing: str,
    result: dict[str, Any],
    model: str,
    raw_args: dict[str, Any] | None = None,
    effective_args: dict[str, Any] | None = None,
    trace_id: str | None = None,
    location_name: str | None = None,
    target_date: str | None = None,
    bike_type: str | None = None,
    route_mode: str | None = None,
) -> None:
    """Store a planned ride without letting persistence failures break planning."""
    user_id = _current_user_id()
    if not user_id:
        logger.warning("Ride log persistence skipped: no authenticated account.")
        return
    try:
        save_ride(
            user_id=user_id,
            prompt=prompt,
            briefing=briefing,
            result=result,
            raw_args=sanitize(raw_args or {}),
            effective_args=sanitize(effective_args or {}),
            trace_id=trace_id,
            session_id=str(st.session_state.get("langfuse_session_id") or "") or None,
            model=model,
            location_name=location_name,
            target_date=target_date,
            bike_type=bike_type,
            route_mode=route_mode,
            verdict=_verdict_from_result(result),
            warnings=result.get("warnings"),
        )
    except Exception as exc:  # noqa: BLE001 - the ride log is best-effort
        logger.warning("Ride log persistence failed: %s", exc)


def _guided_plan_prompt(plan_request: dict[str, Any], result: dict[str, Any]) -> str:
    """Build a readable prompt-like label for a guided-plan ride."""
    saved_prompt = str(plan_request.get("prompt") or "").strip()
    if saved_prompt:
        return saved_prompt
    info = result.get("info") or {}
    start = str(plan_request.get("start_location") or "Unknown start")
    if plan_request.get("route_mode") == "point_to_point":
        destination = str(plan_request.get("destination_location") or "Unknown destination")
        return f"Guided plan: {start} → {destination}"
    distance = info.get("distance_km") if isinstance(info, dict) else None
    if isinstance(distance, (int, float)) and not isinstance(distance, bool):
        return f"Guided plan: {start} · {float(distance):.1f} km"
    return f"Guided plan: {start}"


def _run_gonogo_for_request(
    request: dict[str, Any], *, lat: float, lon: float, bike_type: str
) -> tuple[dict[str, Any] | None, str | None]:
    duration = ext_cast(request.get("gonogo_duration_hours"), float, 2.0)
    target_date_raw = request.get("target_date") or request.get("gonogo_target_date")
    target_date, target_date_error = parse_analysis_date_or_error(target_date_raw)
    if target_date_error:
        return None, target_date_error
    try:
        result = ride_window_planner(
            lat=float(lat),
            lon=float(lon),
            ride_duration_hours=float(duration),
            surface_type=_gonogo_surface_for_bike(str(bike_type)),
            target_date=target_date,
        )
        data = cast(
            dict[str, Any], result.model_dump() if hasattr(result, "model_dump") else result
        )
        return data, None
    except Exception as exc:  # noqa: BLE001 - UI should surface tool failure
        return None, f"{type(exc).__name__}: {exc}"


def _set_progress(progress_bar: Any, value: int, text: str) -> None:
    """Advance the optional mission progress bar without failing the turn."""
    if progress_bar is None:
        return
    progress_bar.progress(max(0, min(100, int(value))), text=text)


def _execute_and_store_request(plan_request: dict) -> None:
    with st.chat_message("assistant"):
        assistant_text, had_visual_result = execute_plan_request(plan_request)
        if not had_visual_result:
            st.markdown(assistant_text)

    stored_text = assistant_text
    st.session_state["messages"].append(
        {
            "role": "assistant",
            "content": append_mission_summary(stored_text),
        }
    )


def render_chat_tab(
    llm: LlamaChatModel | RemoteChatModel | None,
    model_name: str = "unknown",
    llm_hint: str = "",
) -> None:
    section_intro(
        "AI Ride Planner",
        "Chat with BikeScout to generate route plans, tactical overlays, logistics, and exports.",
    )
    ors_available = _ors_api_key_available()
    if not ors_available:
        st.warning(ORS_KEY_REQUIRED_MESSAGE)

    if not st.session_state["messages"]:
        examples = {
            "Gravel": "45 km gravel loop near Girona, Spain with water stops, weather, mud analysis and GPX.",
            "Road": "90 km road ride from Annecy, France to Albertville, France with weather, nutrition and GPX export.",
            "MTB": "30 km MTB loop near Moab, USA, technical trails, avoid urban streets, include weather and GPX.",
            "E-MTB": "50 km e-MTB scenic loop near Innsbruck, Austria with charging stops, weather and altimetry.",
            "Enduro": "25 km enduro ride near Queenstown, New Zealand with hard climbs, weather, mud analysis and GPX.",
        }
        selected_example_type = st.selectbox(
            "Example mission type",
            options=list(examples.keys()),
            index=0,
            key="chat_example_type",
        )
        selected_example = examples[str(selected_example_type)]
        render_empty_state(
            "Start a mission",
            f"Try something like: {selected_example}",
        )
        if st.button("Use this example", key="use_chat_example", disabled=not ors_available):
            st.session_state["pending_chat_prompt"] = selected_example
            st.session_state["pending_chat_hidden"] = False
            st.rerun()

    for message in st.session_state["messages"]:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])

    pending_plan_request = st.session_state.get("pending_plan_request")
    pending_chat_prompt = st.session_state.get("pending_chat_prompt")
    manual_input = st.chat_input("Describe your ride mission...", disabled=not ors_available)

    if not ors_available:
        return

    if pending_plan_request:
        st.session_state["pending_plan_request"] = None
        st.session_state["pending_chat_prompt"] = None
        st.session_state["pending_chat_hidden"] = False

        st.info("Mission received from Plan a Ride. Running route analysis...")
        _execute_and_store_request(pending_plan_request)
        return

    prompt = manual_input
    if not prompt and pending_chat_prompt and not st.session_state.get("pending_chat_hidden"):
        prompt = str(pending_chat_prompt)
        st.session_state["pending_chat_prompt"] = None

    if not prompt:
        return

    if llm is None:
        with st.chat_message("assistant"):
            st.error(
                llm_hint or "AI model not available. Configure the AI engine in the sidebar first."
            )
        return

    st.session_state["messages"].append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    llm_messages = list(st.session_state["messages"])
    rider_knowledge = compute_user_knowledge(_current_user_id())
    knowledge_context = st.session_state.get("mission_context") or {}
    knowledge_bike = knowledge_context.get("bike_type") or extract_bike_type_from_text(prompt)
    knowledge_zone = zone_key(
        knowledge_context.get("location_name") or extract_location_hint(prompt)
    )

    with st.chat_message("assistant"):
        progress_bar = st.progress(
            5, text="Interpreting your request with the selected AI model..."
        )
        with turn_trace(
            session_id=get_or_create_session_id(),
            user_input=prompt,
            model_name=model_name,
        ) as trace:
            with st.spinner("Interpreting your request..."):
                with trace.llm_generation(
                    model=model_name,
                    input_data=[
                        {
                            "role": str(item.get("role", "")),
                            "content": str(item.get("content", "")),
                        }
                        for item in llm_messages
                    ],
                ) as generation:
                    usage_sink: dict[str, int] = {}
                    try:
                        raw_output = generate_tactical_response(
                            llm_messages,
                            llm,
                            mission_context=st.session_state.get("mission_context"),
                            usage_sink=usage_sink,
                            rider_knowledge=rider_knowledge.as_prompt_block(
                                bike_type=knowledge_bike, zone=knowledge_zone
                            ),
                        )
                    except Exception as exc:  # noqa: BLE001 - surface provider failures
                        message = f"AI request failed: {exc}"
                        generation.output = message
                        progress_bar.empty()
                        st.error(message)
                        st.session_state["messages"].append(
                            {"role": "assistant", "content": message}
                        )
                        return
                    generation.output = raw_output
                    generation.usage = usage_sink or None

            _set_progress(progress_bar, 15, "Request interpreted. Preparing the route analysis...")
            final_briefing, had_visual_result = process_local_mcp_request(
                raw_output,
                prompt,
                trace=trace,
                model_name=model_name,
                progress_bar=progress_bar,
            )
            trace.set_output({"briefing": final_briefing, "had_visual_result": had_visual_result})

        clean_briefing = re.sub(r"(?i)TOOL:.*", "", final_briefing, flags=re.DOTALL).strip()

        generic_briefings = {
            "",
            "Completed",
            "Mission Briefing",
            "Analysis complete.",
            "Mission analysis complete.",
        }

        should_render_text = not had_visual_result or clean_briefing not in generic_briefings

        if should_render_text:
            assistant_text = clean_briefing or "Mission analysis complete."
            st.markdown(assistant_text)
        else:
            assistant_text = "Mission generated successfully."

    st.session_state["messages"].append(
        {
            "role": "assistant",
            "content": append_mission_summary(assistant_text),
        }
    )


def execute_plan_request(plan_request: dict) -> tuple[str, bool]:
    if not plan_request:
        return "No plan request found.", False

    try:
        rider_profile = st.session_state["rider_profile"]

        route_mode = plan_request.get("route_mode", "loop")
        start_location = cast(str, plan_request.get("start_location"))
        destination_location = plan_request.get("destination_location")
        bike_type = plan_request.get("bike_type", rider_profile["bike_type"])
        final_bike, is_ebike = normalize_bike_type(bike_type)

        tire_size = normalize_tire_size(
            plan_request.get("tire_size") or rider_profile["tire_size"],
            final_bike,
        )

        setup_args = setup_args_from_request(plan_request, rider_profile, final_bike)
        complexity_val = clamp_complexity(plan_request.get("complexity", 3))
        raw_distance = ext_cast(plan_request.get("distance"), float, 25.0)

        direction_bias = normalize_direction_bias(plan_request.get("direction_bias"))
        avoid_urban = bool(plan_request.get("avoid_urban", False))
        prefer_rural = bool(plan_request.get("prefer_rural", False))
        distance_flex_percent = max(
            0, min(30, ext_cast(plan_request.get("distance_flex_percent"), int, 10))
        )
        priority_mode = str(plan_request.get("priority_mode", "balanced")).strip().lower()
        if priority_mode not in {"balanced", "distance_first", "ride_character_first"}:
            priority_mode = "balanced"
        window_start, window_end = normalize_weather_window(
            plan_request.get("weather_window_start_hour"),
            plan_request.get("weather_window_end_hour"),
        )

        geo = geocode_location(location_name=start_location)
        if getattr(geo, "status", None) != "Success":
            return f"Could not geocode: {start_location}", False

        dest_lat, dest_lon = None, None
        dest_display = None

        if route_mode == "point_to_point":
            if not destination_location:
                return "Please specify both start and destination.", False

            geo_dest = geocode_location(location_name=destination_location)
            if getattr(geo_dest, "status", None) != "Success":
                return f"Could not geocode destination: {destination_location}", False

            dest_lat = float(geo_dest.lat)
            dest_lon = float(geo_dest.lon)
            dest_display = getattr(geo_dest, "display_name", destination_location)

        update_mission_context(
            cast(str, getattr(geo, "display_name", start_location)),
            geo.lat,
            geo.lon,
            {
                "bike_type": final_bike,
                "tire_size": tire_size,
                **setup_args,
                "complexity": difficulty_to_waypoints(complexity_val),
                "direction_bias": direction_bias,
                "avoid_urban": avoid_urban,
                "prefer_rural": prefer_rural,
                "distance_flex_percent": distance_flex_percent,
                "priority_mode": priority_mode,
                "weather_window_start_hour": window_start,
                "weather_window_end_hour": window_end,
            },
            raw_distance if route_mode != "point_to_point" else 0,
            route_mode=route_mode,
            destination_name=dest_display if route_mode == "point_to_point" else None,
            dest_lat=dest_lat,
            dest_lon=dest_lon,
        )

        valid_args = {
            "latitude": float(geo.lat),
            "longitude": float(geo.lon),
            "tire_size": tire_size,
            **setup_args,
            "include_weather": bool(plan_request.get("include_weather", True)),
            "include_mud_analysis": bool(plan_request.get("include_mud", final_bike != "road")),
            "include_nutrition_plan": bool(plan_request.get("include_nutrition", True)),
            "include_poi": bool(plan_request.get("include_poi", True)),
            "include_gpx": bool(plan_request.get("include_gpx", True)),
            "include_map": True,
            "include_altimetry": bool(plan_request.get("include_altimetry", True)),
            "weight_kg": ext_cast(rider_profile.get("weight_kg"), float, 75.0),
            "gender": str(rider_profile.get("gender", "male")),
            "sweat_rate_ml_per_hour": ext_cast(
                plan_request.get("sweat_rate_ml_per_hour"),
                float,
                rider_profile.get("sweat_rate_ml_per_hour"),
            ),
            "seed": random.randint(1, 999999),
            "complexity": difficulty_to_waypoints(complexity_val),
            "bike_type": final_bike,
            "profile": resolve_profile(final_bike),
            "is_ebike": is_ebike,
            "battery_wh": ext_cast(
                plan_request.get("battery_wh", rider_profile.get("battery_wh")), int, 625
            ),
            "motor_power_limit_w": ext_cast(
                plan_request.get("motor_power_limit_w", rider_profile.get("motor_power_limit_w")),
                int,
                None,
            ),
            "fitness_level": str(rider_profile.get("fitness_level", "intermediate")),
            "direction_bias": direction_bias,
            "avoid_urban": avoid_urban,
            "prefer_rural": prefer_rural,
            "distance_flex_percent": distance_flex_percent,
            "priority_mode": priority_mode,
        }
        if window_start is not None:
            valid_args["weather_window_start_hour"] = window_start
        if window_end is not None:
            valid_args["weather_window_end_hour"] = window_end

        if route_mode == "point_to_point":
            valid_args["dest_latitude"] = float(cast(float, dest_lat))
            valid_args["dest_longitude"] = float(cast(float, dest_lon))
        else:
            valid_args["total_length_km"] = raw_distance

        log_payload("ENGINE_REQUEST", valid_args)

        set_active_knowledge_zone(getattr(geo, "display_name", start_location))
        result = trail_scout_simple(**valid_args)
        res_data = cast(
            dict[str, Any],
            result.model_dump() if hasattr(result, "model_dump") else result,
        )

        log_payload("ENGINE_RESPONSE", res_data)
        log_advisories(res_data.get("warnings"))

        if not res_data or res_data.get("status") != "Success":
            return "The system could not generate a route for this configuration.", False

        gonogo_data, gonogo_error = _run_gonogo_for_request(
            plan_request, lat=float(geo.lat), lon=float(geo.lon), bike_type=final_bike
        )
        if gonogo_data is not None:
            res_data["ride_window_planner"] = gonogo_data
        if gonogo_error:
            res_data["ride_window_planner_error"] = gonogo_error

        apply_mud_ground_truth(
            res_data,
            compute_user_knowledge(_current_user_id()),
            getattr(geo, "display_name", start_location),
        )

        _persist_ride(
            prompt=_guided_plan_prompt(plan_request, res_data),
            briefing="Mission generated successfully.",
            result=res_data,
            model="guided-planner",
            raw_args=plan_request,
            effective_args=valid_args,
            location_name=str(getattr(geo, "display_name", start_location)),
            target_date=str(plan_request.get("target_date") or "") or None,
            bike_type=final_bike,
            route_mode=route_mode,
        )

        reset_climb_profile_state()
        render_route_results(res_data)
        return "Mission generated successfully.", True

    except Exception as e:
        st.error("Something went wrong while planning the route.")
        with st.expander("Technical details"):
            st.code(f"{type(e).__name__}: {e}", language="text")
        return "Unable to complete route planning.", False


def process_local_mcp_request(
    raw_llm_json: str,
    user_input: str,
    trace: TurnTrace | None = None,
    model_name: str = "unknown",
    progress_bar: Any = None,
) -> tuple[str, bool]:
    trace = trace or TurnTrace()
    res_data = None
    briefing_text = "Analysis complete."
    had_visual_result = False

    with st.status("Executing analysis...", expanded=True) as status_box:
        if progress_bar is None:
            progress_bar = st.progress(0, text="Executing analysis...")
        try:
            clean_json_str = raw_llm_json.strip()
            if clean_json_str.startswith("```json"):
                clean_json_str = clean_json_str[7:-3].strip()
            elif clean_json_str.startswith("```"):
                clean_json_str = clean_json_str[3:-3].strip()

            data = json.loads(clean_json_str)
            briefing_text = data.get("briefing", "Analysis complete.")
            can_execute = data.get("can_execute", False)
            tool_data = data.get("tool") or {}
            args = tool_data.get("args") or {}
            raw_args = dict(args)
            knowledge = compute_user_knowledge(_current_user_id())
            fresh_mission = not bool(st.session_state.get("mission_context"))
            _set_progress(progress_bar, 20, "Request understood.")

            # User-friendly date guard: catch invalid/too-far dates even when model set can_execute=false.
            raw_target_date = args.get("target_date") or args.get("gonogo_target_date")
            if raw_target_date:
                parsed_target_date, target_date_error = parse_analysis_date_or_error(
                    raw_target_date
                )
                if target_date_error:
                    default_date = get_default_analysis_date().isoformat()
                    max_date = get_max_analysis_date().isoformat()
                    status_box.update(label="Date not supported", state="error")
                    _set_progress(
                        progress_bar, 20, "Analysis stopped: date outside the forecast window."
                    )
                    friendly = (
                        f"Non posso generare l'analisi per la data **{raw_target_date}**. "
                        f"Le previsioni meteo oltre 5 giorni non sono abbastanza affidabili. "
                        f"Scegli una data tra **{default_date}** (domani) e **{max_date}**."
                    )
                    return friendly, False
                args["target_date"] = parsed_target_date

            if not can_execute or not tool_data:
                # If model refused due to too-far date in free text, give friendly deterministic message.
                date_matches = re.findall(r"(20\d{2}-\d{2}-\d{2})", f"{user_input} {briefing_text}")
                for dm in date_matches:
                    _, dm_err = parse_analysis_date_or_error(dm)
                    if dm_err and "beyond 5 days" in dm_err.lower():
                        default_date = get_default_analysis_date().isoformat()
                        max_date = get_max_analysis_date().isoformat()
                        status_box.update(label="Date not supported", state="error")
                        _set_progress(
                            progress_bar,
                            20,
                            "Analysis stopped: date outside the forecast window.",
                        )
                        return (
                            f"Non posso generare l'analisi per la data **{dm}**. "
                            f"Le previsioni meteo oltre 5 giorni non sono abbastanza affidabili. "
                            f"Scegli una data tra **{default_date}** (domani) e **{max_date}**."
                        ), False
                status_box.update(label="Completed", state="complete")
                _set_progress(progress_bar, 100, "Analysis complete.")
                return briefing_text, False

            tool_name = tool_data.get("name")

            parsed_distance = extract_distance_km_from_text(user_input)
            parsed_direction_bias = extract_direction_bias_from_text(user_input)
            parsed_avoid_urban = extract_avoid_urban_from_text(user_input)
            parsed_prefer_rural = extract_prefer_rural_from_text(user_input)
            parsed_flex_percent, parsed_priority_mode = extract_distance_flex_from_text(user_input)

            if parsed_distance is not None and not args.get("distance"):
                args["distance"] = parsed_distance

            if parsed_direction_bias and not args.get("direction_bias"):
                args["direction_bias"] = parsed_direction_bias

            if parsed_avoid_urban and "avoid_urban" not in args:
                args["avoid_urban"] = True

            if parsed_prefer_rural and "prefer_rural" not in args:
                args["prefer_rural"] = True

            if parsed_priority_mode and not args.get("priority_mode"):
                args["priority_mode"] = parsed_priority_mode

            if not args.get("target_date"):
                args["target_date"] = get_default_analysis_date().isoformat()

            if tool_name != "trail_scout_simple":
                status_box.update(label="Completed", state="complete")
                _set_progress(progress_bar, 100, "Analysis complete.")
                return briefing_text, False

            route_mode = resolve_route_mode(args, user_input)
            dest_lat, dest_lon = None, None
            dest_display = None

            location_query = resolve_location_query(args, user_input)
            if not location_query:
                status_box.update(label="Geolocation failed", state="error")
                _set_progress(progress_bar, 35, "Analysis stopped: starting location missing.")
                return "Please specify a starting location.", False

            _set_progress(progress_bar, 35, "Resolving the starting location...")
            geo = geocode_location(location_name=location_query)
            if getattr(geo, "status", None) != "Success":
                status_box.update(label="Geolocation failed", state="error")
                _set_progress(progress_bar, 35, "Analysis stopped: location not found.")
                return f"Could not geocode: {location_query}", False

            if route_mode == "point_to_point":
                dest_name = args.get("destination_name") or (
                    st.session_state.get("mission_context") or {}
                ).get("destination_name")
                if not dest_name:
                    ab = extract_point_to_point(user_input)
                    if ab:
                        dest_name = ab[1]
                if not dest_name:
                    status_box.update(label="Missing destination", state="error")
                    _set_progress(progress_bar, 35, "Analysis stopped: destination missing.")
                    return "Please specify both start and destination.", False

                geo_dest = geocode_location(location_name=dest_name)
                if getattr(geo_dest, "status", None) != "Success":
                    status_box.update(label="Destination geolocation failed", state="error")
                    _set_progress(progress_bar, 35, "Analysis stopped: destination not found.")
                    return f"Could not geocode destination: {dest_name}", False

                dest_lat = float(geo_dest.lat)
                dest_lon = float(geo_dest.lon)
                dest_display = getattr(geo_dest, "display_name", dest_name)

            args["latitude"] = geo.lat
            args["longitude"] = geo.lon
            display_name = getattr(geo, "display_name", location_query)
            _set_progress(progress_bar, 45, "Location resolved. Preparing the mission...")

            raw_distance = ext_cast(args.get("distance"), float, 25.0)
            if raw_distance and raw_distance > 1000:
                raw_distance = raw_distance / 1000

            args = apply_text_overrides(args, user_input)

            final_bike, is_ebike = normalize_bike_type(args.get("bike_type"))
            context_knowledge = knowledge.for_context(
                bike_type=final_bike, zone=zone_key(display_name)
            )

            knowledge_flex = context_knowledge.active_value("distance_flex_percent")
            if parsed_priority_mode is None and fresh_mission and knowledge_flex is not None:
                args["distance_flex_percent"] = knowledge_flex
            elif "distance_flex_percent" not in args:
                args["distance_flex_percent"] = parsed_flex_percent

            knowledge_complexity = context_knowledge.active_value("complexity")
            if (
                fresh_mission
                and extract_complexity_from_text(user_input) is None
                and knowledge_complexity is not None
            ):
                args["complexity"] = knowledge_complexity

            knowledge_fitness = context_knowledge.active_value("fitness_level")
            if (
                fresh_mission
                and knowledge_fitness is not None
                and extract_fitness_level_from_text(user_input) is None
            ):
                args["fitness_level"] = knowledge_fitness

            complexity_val = clamp_complexity(args.get("complexity", 3))
            args["complexity"] = complexity_val

            rider_profile = st.session_state["rider_profile"]
            normalized_tire_size = normalize_tire_size(
                args.get("tire_size") or rider_profile["tire_size"],
                final_bike,
            )
            setup_profile = dict(rider_profile)
            mission_context = st.session_state.get("mission_context") or {}
            for key in ("tire_width_mm", "rim_internal_width_mm", "casing_type", "tubeless"):
                if mission_context.get(key) is not None:
                    setup_profile[key] = mission_context[key]
            setup_args = setup_args_from_request(args, setup_profile, final_bike)

            direction_bias = normalize_direction_bias(
                args.get("direction_bias")
                or (st.session_state.get("mission_context") or {}).get("direction_bias")
            )
            avoid_urban = bool(
                args.get(
                    "avoid_urban",
                    (st.session_state.get("mission_context") or {}).get("avoid_urban", False),
                )
            )
            prefer_rural = bool(
                args.get(
                    "prefer_rural",
                    (st.session_state.get("mission_context") or {}).get("prefer_rural", False),
                )
            )
            distance_flex_percent = max(
                0,
                min(
                    30,
                    ext_cast(
                        args.get(
                            "distance_flex_percent",
                            (st.session_state.get("mission_context") or {}).get(
                                "distance_flex_percent", 10
                            ),
                        ),
                        int,
                        10,
                    ),
                ),
            )
            priority_mode = (
                str(
                    args.get(
                        "priority_mode",
                        (st.session_state.get("mission_context") or {}).get(
                            "priority_mode", "balanced"
                        ),
                    )
                )
                .strip()
                .lower()
            )
            if priority_mode not in {"balanced", "distance_first", "ride_character_first"}:
                priority_mode = "balanced"

            target_date = str(args.get("target_date") or get_default_analysis_date().isoformat())
            window_start, window_end = normalize_weather_window(
                args.get(
                    "weather_window_start_hour",
                    mission_context.get("weather_window_start_hour"),
                ),
                args.get(
                    "weather_window_end_hour",
                    mission_context.get("weather_window_end_hour"),
                ),
            )

            update_mission_context(
                display_name,
                geo.lat,
                geo.lon,
                {
                    **args,
                    "bike_type": final_bike,
                    "tire_size": normalized_tire_size,
                    **setup_args,
                    "direction_bias": direction_bias,
                    "avoid_urban": avoid_urban,
                    "prefer_rural": prefer_rural,
                    "distance_flex_percent": distance_flex_percent,
                    "priority_mode": priority_mode,
                    "target_date": target_date,
                    "weather_window_start_hour": window_start,
                    "weather_window_end_hour": window_end,
                },
                raw_distance if route_mode != "point_to_point" else 0,
                route_mode=route_mode,
                destination_name=dest_display if route_mode == "point_to_point" else None,
                dest_lat=dest_lat,
                dest_lon=dest_lon,
            )

            valid_args = {
                "latitude": float(cast(Any, args.get("latitude"))),
                "longitude": float(cast(Any, args.get("longitude"))),
                "tire_size": normalized_tire_size,
                **setup_args,
                "target_date": target_date,
                "include_weather": True,
                "include_mud_analysis": (
                    wants_overlay(
                        user_input,
                        args.get("include_mud_analysis"),
                        ("mud", "muddy", "wet trail", "trail condition", "trail conditions"),
                    )
                    or (final_bike != "road" and args.get("include_mud_analysis") is not False)
                ),
                "include_nutrition_plan": wants_overlay(
                    user_input,
                    args.get("include_nutrition_plan"),
                    ("nutrition", "fueling", "hydration", "carbs", "electrolytes", "food", "snack"),
                ),
                "include_poi": wants_overlay(
                    user_input,
                    args.get("include_poi"),
                    ("poi", "amenities", "water", "bars", "places"),
                ),
                "include_gpx": wants_overlay(
                    user_input,
                    args.get("include_gpx"),
                    ("gpx", "track", "download", ".gpx"),
                ),
                "include_map": True,
                "include_altimetry": True,
                "weight_kg": ext_cast(args.get("weight_kg"), float, rider_profile["weight_kg"]),
                "gender": str(args.get("gender") or rider_profile["gender"]),
                "sweat_rate_ml_per_hour": ext_cast(
                    args.get("sweat_rate_ml_per_hour"),
                    float,
                    rider_profile.get("sweat_rate_ml_per_hour"),
                ),
                "seed": random.randint(1, 999999),
                "complexity": difficulty_to_waypoints(complexity_val),
                "bike_type": final_bike,
                "profile": resolve_profile(final_bike),
                "is_ebike": is_ebike,
                "battery_wh": ext_cast(
                    args.get("battery_wh", rider_profile.get("battery_wh")), int, 625
                ),
                "motor_power_limit_w": ext_cast(
                    args.get("motor_power_limit_w", rider_profile.get("motor_power_limit_w")),
                    int,
                    None,
                ),
                "fitness_level": str(args.get("fitness_level") or rider_profile["fitness_level"]),
                "direction_bias": direction_bias,
                "avoid_urban": avoid_urban,
                "prefer_rural": prefer_rural,
                "distance_flex_percent": distance_flex_percent,
                "priority_mode": priority_mode,
            }
            if window_start is not None:
                valid_args["weather_window_start_hour"] = window_start
            if window_end is not None:
                valid_args["weather_window_end_hour"] = window_end

            if route_mode == "point_to_point":
                if dest_lat is None or dest_lon is None:
                    status_box.update(label="Missing destination coordinates", state="error")
                    return "Destination coordinates are missing for the A → B route.", False
                valid_args["dest_latitude"] = float(dest_lat)
                valid_args["dest_longitude"] = float(dest_lon)
                valid_args.pop("total_length_km", None)
            else:
                valid_args["total_length_km"] = raw_distance
                valid_args.pop("dest_latitude", None)
                valid_args.pop("dest_longitude", None)

            trace.record_normalization(raw_args, valid_args)

            debug_args = dict(valid_args)
            debug_args["route_mode"] = route_mode
            debug_args["original_tire_size"] = args.get("tire_size")
            debug_args["normalized_tire_size"] = normalized_tire_size
            log_payload("ENGINE_REQUEST", debug_args)
            log_payload("LLM_ARGS", args)

            set_active_knowledge_zone(display_name)
            _set_progress(progress_bar, 55, "Scouting route, weather, terrain and TAEL mud...")
            with trace.tool_call(name="trail_scout_simple", args=valid_args) as tool_record:
                result = trail_scout_simple(**valid_args)
                res_data = cast(
                    dict[str, Any],
                    result.model_dump() if hasattr(result, "model_dump") else result,
                )
                tool_record.output = res_data

            status_box.update(label="Checking ride window...", state="running")
            _set_progress(progress_bar, 75, "Route ready. Checking the ride window...")
            gonogo_duration = ext_cast(args.get("gonogo_duration_hours"), float, 2.0)
            gonogo_result, gonogo_error = _run_gonogo_for_request(
                {
                    "gonogo_duration_hours": gonogo_duration,
                    "target_date": target_date,
                },
                lat=float(cast(Any, args.get("latitude"))),
                lon=float(cast(Any, args.get("longitude"))),
                bike_type=final_bike,
            )
            if gonogo_result is not None:
                res_data["ride_window_planner"] = gonogo_result
            if gonogo_error:
                res_data["ride_window_planner_error"] = gonogo_error

            apply_mud_ground_truth(
                res_data,
                compute_user_knowledge(_current_user_id()),
                str(display_name or extract_location_hint(user_input) or ""),
            )
            _set_progress(
                progress_bar, 90, "Ride window checked. Preparing the briefing and exports..."
            )

            log_payload("ENGINE_RESPONSE", res_data)
            log_advisories(res_data.get("warnings"))
            trace.record_decision(
                warnings=res_data.get("warnings"),
                gonogo=gonogo_result,
                gonogo_error=gonogo_error,
            )

            if not res_data or res_data.get("status") != "Success":
                status_box.update(label="Route planning failed", state="error")
                _set_progress(progress_bar, 75, "Analysis stopped: no route matched.")
                if route_mode == "point_to_point":
                    st.error(
                        "No valid A → B route matched the current parameters. Try adjusting start/destination or bike setup."
                    )
                else:
                    st.error(
                        "No route matched the current parameters. Try changing location, bike type, or distance."
                    )
                return "The system could not generate a route for this configuration.", False

            status_box.update(label="Analysis complete", state="complete")
            _set_progress(progress_bar, 100, "Analysis complete.")

            _persist_ride(
                prompt=user_input,
                briefing=briefing_text,
                result=res_data,
                model=model_name,
                raw_args=raw_args,
                effective_args=valid_args,
                trace_id=getattr(trace, "trace_id", None),
                location_name=str(display_name),
                target_date=target_date,
                bike_type=final_bike,
                route_mode=route_mode,
            )

        except Exception as e:
            status_box.update(label="Analysis interrupted", state="error")
            st.error("Something went wrong while planning the route.")
            with st.expander("Technical details"):
                st.code(f"{type(e).__name__}: {e}", language="text")
            return "Unable to complete route planning.", False

    if res_data:
        reset_climb_profile_state()
        render_route_results(res_data)
        had_visual_result = True

    return briefing_text, had_visual_result


def render_plan_tab() -> None:
    section_intro(
        "Guided ride planning",
        "For users who prefer form-driven planning instead of free-form chat.",
    )
    ors_available = _ors_api_key_available()
    if not ors_available:
        st.warning(ORS_KEY_REQUIRED_MESSAGE)
    rider = st.session_state["rider_profile"]

    route_mode = st.radio(
        "Route mode",
        options=["Circular / Loop", "A → B"],
        horizontal=True,
        key="guided_route_mode_selector",
    )

    if route_mode == "A → B":
        st.caption(
            "For point-to-point missions, the engine will compute the real route distance automatically."
        )

    with st.form("guided_plan_form"):
        st.markdown("### Rider setup")
        st.caption("Defaults for guided planning. In chat, state your details in the message.")
        render_rider_profile_fields(show_heading=False)
        rider = st.session_state["rider_profile"]

        st.markdown("### Bike setup")
        bike1, bike2 = st.columns(2)
        with bike1:
            bike_type = cast(
                str,
                st.selectbox(
                    "Bike type",
                    ["mtb", "road", "gravel", "e-mtb", "enduro"],
                    key="guided_bike_type",
                ),
            )
        with bike2:
            available_tires = ["32", "29", "27.5", "700c", "650b"]
            rider_tire = rider["tire_size"] if rider["tire_size"] in available_tires else "29"
            tire_size = st.selectbox(
                "Tire size",
                available_tires,
                index=available_tires.index(rider_tire),
                key="guided_tire_size",
            )

        rider_defaults = st.session_state.get("rider_profile", {})
        setup1, setup2, setup3, setup4 = st.columns(4)
        with setup1:
            guided_width = ext_cast(
                rider_defaults.get("tire_width_mm"),
                int,
                default_tire_width_mm(bike_type),
            )
            tire_width_mm = st.number_input(
                "Tire width (mm)",
                min_value=18,
                max_value=75,
                value=int(guided_width),
                key="guided_tire_width_mm",
            )
        with setup2:
            guided_rim = ext_cast(
                rider_defaults.get("rim_internal_width_mm"),
                int,
                default_rim_internal_width_mm(bike_type),
            )
            rim_internal_width_mm = st.number_input(
                "Rim internal (mm)",
                min_value=10,
                max_value=45,
                value=int(guided_rim),
                key="guided_rim_internal_width_mm",
            )
        with setup3:
            casing_options = ["xc", "trail", "enduro", "dh"]
            guided_casing = str(rider_defaults.get("casing_type") or default_casing_type(bike_type))
            if guided_casing not in casing_options:
                guided_casing = "trail"
            casing_type = st.selectbox(
                "Casing",
                casing_options,
                index=casing_options.index(guided_casing),
                key="guided_casing_type",
            )
        with setup4:
            tubeless = st.checkbox(
                "Tubeless setup",
                value=bool(rider_defaults.get("tubeless", True)),
                key="guided_tubeless",
            )

        st.markdown("### Route setup")
        rs1, rs2 = st.columns(2)
        with rs1:
            complexity = st.slider(
                "Difficulty",
                min_value=1,
                max_value=5,
                value=3,
                key="guided_complexity",
            )
            start_location = st.text_input(
                "Start location",
                placeholder="e.g. Trento, Italy",
                key="guided_start_location",
            )
            if route_mode == "Circular / Loop":
                distance = st.number_input(
                    "Distance (km)",
                    min_value=5.0,
                    max_value=250.0,
                    value=35.0,
                    key="guided_distance",
                )
            else:
                st.info("Distance is computed automatically for A → B routes.")
                distance = None
            direction_bias = st.multiselect(
                "Preferred direction",
                options=["north", "south", "east", "west"],
                default=[],
                help="Bias loop generation toward one or more directions relative to the start area.",
                key="guided_direction_bias",
            )

        with rs2:
            distance_flex_percent = st.slider(
                "Distance flexibility (%)",
                min_value=0,
                max_value=30,
                value=10,
                help="Allowed tolerance around target distance when the route character matters more than exact mileage.",
                key="guided_distance_flex_percent",
            )
            target_date = st.date_input(
                "Analysis date",
                value=get_default_analysis_date(),
                min_value=get_default_analysis_date(),
                max_value=get_max_analysis_date(),
                key="guided_target_date",
                help="Used for weather, mud and planning tools. Default: tomorrow. Max: 5 days ahead for reliable forecast.",
            )
            goal = cast(
                str,
                st.selectbox(
                    "Ride goal",
                    ["scenic", "training", "technical", "easy", "family"],
                    key="guided_goal",
                ),
            )
            if route_mode == "A → B":
                destination_location = st.text_input(
                    "Destination",
                    placeholder="e.g. Bolzano, Italy",
                    key="guided_destination",
                )
            else:
                destination_location = ""
                st.empty()
            priority_mode = st.selectbox(
                "Priority mode",
                ["balanced", "distance_first", "ride_character_first"],
                index=0,
                help="Choose whether the engine should prioritize exact mileage or the qualitative character of the ride.",
                key="guided_priority_mode",
            )

        avoid_col, rural_col = st.columns(2)
        with avoid_col:
            avoid_urban = st.checkbox(
                "Avoid urban streets",
                value=False,
                help="Bias the route away from denser city sections when possible.",
                key="guided_avoid_urban",
            )
        with rural_col:
            prefer_rural = st.checkbox(
                "Prefer countryside / quieter roads",
                value=False,
                help="Bias the route toward quieter, lower-density rural roads when possible.",
                key="guided_prefer_rural",
            )

        st.markdown("### Ride window")
        st.caption(
            "Leave a field empty for the duration-aware window from the forecast reference hour. "
            "Set one or both inclusive hours (0-23) to analyze a specific time slot."
        )
        ww1, ww2 = st.columns(2)
        with ww1:
            window_start_input = st.number_input(
                "Start hour (0-23)",
                min_value=0,
                max_value=23,
                value=None,
                placeholder="Automatic",
                key="guided_weather_window_start",
            )
        with ww2:
            window_end_input = st.number_input(
                "End hour (0-23)",
                min_value=0,
                max_value=23,
                value=None,
                placeholder="Automatic",
                key="guided_weather_window_end",
            )
        custom_window = window_start_input is not None or window_end_input is not None

        st.markdown("### Options")
        o1, o2, o3 = st.columns(3)
        with o1:
            include_poi = st.checkbox("Amenities / POI", value=True, key="guided_poi")
            include_weather = st.checkbox("Weather", value=True, key="guided_weather")
        with o2:
            include_gpx = st.checkbox("GPX export", value=True, key="guided_gpx")
            include_mud = st.checkbox("Mud analysis", value=bike_type != "road", key="guided_mud")
        with o3:
            include_nutrition = st.checkbox("Nutrition plan", value=True, key="guided_nutrition")
            include_altimetry = st.checkbox("Altimetry", value=True, key="guided_altimetry")

        submitted = st.form_submit_button(
            "Generate ride plan", type="primary", disabled=not ors_available
        )

    if submitted:
        if not start_location:
            st.error("Please enter a start location.")
            return
        if route_mode == "A → B" and not destination_location:
            st.error("Please enter a destination for the A → B route.")
            return
        if (
            custom_window
            and window_start_input is not None
            and window_end_input is not None
            and window_end_input < window_start_input
        ):
            st.error("The ride window end hour must be at or after the start hour.")
            return

        goal_hint = {
            "scenic": "with scenic roads and nice views",
            "training": "optimized for training",
            "technical": "with more technical terrain",
            "easy": "easy and relaxed",
            "family": "safe and beginner friendly",
        }[goal]

        if route_mode == "Circular / Loop":
            prompt = (
                f"Plan a {distance} km {bike_type} circular loop near {start_location} "
                f"{goal_hint}, tire size {tire_size}, tire width {tire_width_mm}mm, "
                f"difficulty {complexity}. "
            )
        else:
            prompt = (
                f"Plan a {bike_type} route from {start_location} to {destination_location} "
                f"{goal_hint}, tire size {tire_size}, tire width {tire_width_mm}mm, "
                f"difficulty {complexity}. "
            )

        if direction_bias:
            if len(direction_bias) == 1:
                prompt += f"Keep it mostly to the {direction_bias[0]}. "
            else:
                prompt += f"Keep it mostly to the {' and '.join(direction_bias)}. "

        if avoid_urban:
            prompt += "Avoid urban streets. "

        if prefer_rural:
            prompt += "Prefer countryside or quieter roads. "

        if priority_mode == "distance_first":
            prompt += "Keep the route as close as possible to the requested distance. "
        elif priority_mode == "ride_character_first":
            prompt += "Prioritize the character of the ride over exact mileage. "
        else:
            prompt += "Balance route character and distance. "

        if distance_flex_percent == 0:
            prompt += "The distance should be exact if possible. "
        else:
            prompt += f"Allow about {distance_flex_percent}% flexibility on the target distance. "

        if include_poi:
            prompt += "Include POIs and amenities. "
        if include_weather:
            prompt += "Include weather. "
        if include_mud:
            prompt += "Include mud analysis. "
        if include_nutrition:
            prompt += "Include nutrition advice. "
        if include_gpx:
            prompt += "Include GPX export. "
        if include_altimetry:
            prompt += "Include altimetry. "
        if custom_window:
            start_label = (
                f"{int(window_start_input):02d}:00"
                if window_start_input is not None
                else "the forecast reference hour"
            )
            end_label = (
                f"{int(window_end_input):02d}:00"
                if window_end_input is not None
                else "the mission-duration default"
            )
            prompt += f"Analyze weather in the ride window {start_label}–{end_label}. "
        prompt += f"Target analysis date {target_date.isoformat()}. "

        plan_request = {
            "route_mode": "point_to_point" if route_mode == "A → B" else "loop",
            "prompt": prompt,
            "start_location": start_location,
            "destination_location": destination_location if route_mode == "A → B" else None,
            "distance": float(distance) if distance is not None else None,
            "bike_type": bike_type,
            "tire_size": tire_size,
            "tire_width_mm": tire_width_mm,
            "rim_internal_width_mm": rim_internal_width_mm,
            "casing_type": casing_type,
            "tubeless": tubeless,
            "complexity": complexity,
            "goal": goal,
            "direction_bias": direction_bias,
            "avoid_urban": avoid_urban,
            "prefer_rural": prefer_rural,
            "distance_flex_percent": distance_flex_percent,
            "priority_mode": priority_mode,
            "target_date": target_date.isoformat(),
            "weather_window_start_hour": (
                int(window_start_input) if window_start_input is not None else None
            ),
            "weather_window_end_hour": (
                int(window_end_input) if window_end_input is not None else None
            ),
            "include_poi": include_poi,
            "include_weather": include_weather,
            "include_mud": include_mud,
            "include_nutrition": include_nutrition,
            "include_gpx": include_gpx,
            "include_altimetry": include_altimetry,
        }

        st.session_state["pending_plan_request"] = plan_request
        st.session_state["pending_chat_prompt"] = prompt
        st.session_state["pending_chat_hidden"] = True
        st.session_state["pending_tab_redirect"] = "Chat Planner"
        st.rerun()


def _ride_label(ride: dict[str, Any]) -> str:
    """Build a compact, unique label for the saved-ride selector."""
    created = str(ride.get("created_at") or "")[:10]
    location = str(ride.get("location_name") or "Unknown location")
    distance = ride.get("distance_km")
    distance_text = (
        f"{float(distance):.1f} km"
        if isinstance(distance, (int, float)) and not isinstance(distance, bool)
        else "Distance not recorded"
    )
    parts = [f"#{ride['id']}", created, location, distance_text]
    verdict = ride.get("verdict")
    if verdict:
        parts.append(str(verdict))
    rating = ride.get("user_rating")
    if rating is not None:
        parts.append(f"{int(rating)}/5")
    return " · ".join(parts)


def _feedback_option_label(options: dict[str, str], value: Any) -> str:
    return options.get(str(value), str(value))


def _render_ride_feedback_form(ride: dict[str, Any]) -> None:
    ride_id = int(ride["id"])
    user_id = _current_user_id()
    existing = get_feedback(ride_id, user_id=user_id)
    route_fit_labels = {"matched": "On target", "close": "Close enough", "missed": "Missed"}
    condition_labels = {"as_forecast": "As forecast", "mixed": "Mixed", "off": "Off"}
    fueling_labels = {"right": "Right", "close": "Close", "wrong": "Wrong"}
    effort_labels = {"too_easy": "Too easy", "right": "Right", "too_hard": "Too hard"}
    distance_labels = {"too_short": "Too short", "right": "Right", "too_long": "Too long"}
    battery_labels = {
        "less": "Less than planned",
        "as_planned": "As planned",
        "more": "More than planned",
    }
    mud_actual_labels = {
        "dry": "Dry",
        "damp": "Damp",
        "muddy": "Muddy",
        "very_muddy": "Very muddy",
    }
    is_ebike_ride = normalize_bike_type(ride.get("bike_type"))[1]
    is_offroad_ride = normalize_bike_type(ride.get("bike_type"))[0] in {
        "mtb",
        "gravel",
        "enduro",
        "e-mtb",
    }

    st.markdown("### Post-ride feedback")
    if existing:
        saved_parts = [
            f"route fit **{_feedback_option_label(route_fit_labels, existing.get('route_fit'))}**",
            f"conditions **{_feedback_option_label(condition_labels, existing.get('conditions'))}**",
            f"fueling **{_feedback_option_label(fueling_labels, existing.get('fueling'))}**",
        ]
        if existing.get("effort"):
            saved_parts.append(
                f"effort **{_feedback_option_label(effort_labels, existing.get('effort'))}**"
            )
        if existing.get("distance_fit"):
            saved_parts.append(
                "distance "
                f"**{_feedback_option_label(distance_labels, existing.get('distance_fit'))}**"
            )
        if existing.get("battery_fit"):
            saved_parts.append(
                f"battery **{_feedback_option_label(battery_labels, existing.get('battery_fit'))}**"
            )
        if existing.get("mud_actual"):
            saved_parts.append(
                f"actual mud **{_feedback_option_label(mud_actual_labels, existing.get('mud_actual'))}**"
            )
        saved_parts.append(f"rating **{existing.get('rating')}/5**")
        st.info(
            f"Saved {str(existing.get('created_at') or '')[:10]}: " + ", ".join(saved_parts) + "."
        )
        if existing.get("scores_synced"):
            st.caption("Verdict accuracy and rating are linked to the original planner trace.")
        elif ride.get("trace_id"):
            st.caption("Saved locally. Trace scoring is pending or unavailable.")
        else:
            st.caption("Saved locally. This ride has no linked planner trace.")

    with st.form(f"ride_feedback_form_{ride_id}"):
        first_row = st.columns(3)
        with first_row[0]:
            route_fit = cast(
                str | None,
                st.segmented_control(
                    "Route fit",
                    options=list(ROUTE_FIT_OPTIONS),
                    format_func=lambda value: _feedback_option_label(route_fit_labels, value),
                    default=existing.get("route_fit") if existing else None,
                    key=f"ride_feedback_route_fit_{ride_id}",
                ),
            )
        with first_row[1]:
            effort = cast(
                str | None,
                st.segmented_control(
                    "Effort",
                    options=list(EFFORT_OPTIONS),
                    format_func=lambda value: _feedback_option_label(effort_labels, value),
                    default=existing.get("effort") if existing else None,
                    key=f"ride_feedback_effort_{ride_id}",
                ),
            )
        with first_row[2]:
            distance_fit = cast(
                str | None,
                st.segmented_control(
                    "Distance",
                    options=list(DISTANCE_FIT_OPTIONS),
                    format_func=lambda value: _feedback_option_label(distance_labels, value),
                    default=existing.get("distance_fit") if existing else None,
                    key=f"ride_feedback_distance_{ride_id}",
                ),
            )

        second_row = st.columns(2)
        with second_row[0]:
            conditions = cast(
                str | None,
                st.segmented_control(
                    "Terrain and weather",
                    options=list(CONDITION_OPTIONS),
                    format_func=lambda value: _feedback_option_label(condition_labels, value),
                    default=existing.get("conditions") if existing else None,
                    key=f"ride_feedback_conditions_{ride_id}",
                ),
            )
        with second_row[1]:
            fueling = cast(
                str | None,
                st.segmented_control(
                    "Nutrition and hydration",
                    options=list(FUELING_OPTIONS),
                    format_func=lambda value: _feedback_option_label(fueling_labels, value),
                    default=existing.get("fueling") if existing else None,
                    key=f"ride_feedback_fueling_{ride_id}",
                ),
            )

        battery_fit: str | None = None
        if is_ebike_ride:
            battery_fit = cast(
                str | None,
                st.segmented_control(
                    "Battery use vs estimate",
                    options=list(BATTERY_FIT_OPTIONS),
                    format_func=lambda value: _feedback_option_label(battery_labels, value),
                    default=existing.get("battery_fit") if existing else None,
                    key=f"ride_feedback_battery_{ride_id}",
                ),
            )

        mud_actual: str | None = None
        if is_offroad_ride:
            mud_actual = cast(
                str | None,
                st.segmented_control(
                    "Actual mud (ground truth)",
                    options=list(MUD_ACTUAL_OPTIONS),
                    format_func=lambda value: _feedback_option_label(mud_actual_labels, value),
                    default=existing.get("mud_actual") if existing else None,
                    key=f"ride_feedback_mud_actual_{ride_id}",
                    help=(
                        "Optional. Use this when the real trail was clearly drier or muddier "
                        "than the forecast. It calibrates mud guidance for the same area and soil."
                    ),
                ),
            )

        rating_default = None
        if existing and isinstance(existing.get("rating"), int):
            rating_default = max(0, min(4, int(existing["rating"]) - 1))
        rating_selection = st.feedback(
            "stars",
            key=f"ride_feedback_rating_{ride_id}",
            default=rating_default,
        )
        note = st.text_area(
            "Optional note",
            value=str(existing.get("note") or "") if existing else "",
            max_chars=500,
            key=f"ride_feedback_note_{ride_id}",
        )
        submitted = st.form_submit_button("Save feedback", type="primary")

    if not submitted:
        return
    if (
        not route_fit
        or not effort
        or not distance_fit
        or not conditions
        or not fueling
        or rating_selection is None
    ):
        st.warning("Choose all five answers and a star rating before saving.")
        return

    try:
        feedback = save_feedback(
            ride_id,
            user_id=user_id,
            route_fit=route_fit,
            conditions=conditions,
            fueling=fueling,
            effort=effort,
            distance_fit=distance_fit,
            battery_fit=battery_fit,
            mud_actual=mud_actual,
            rating=int(rating_selection) + 1,
            note=note.strip() or None,
        )
    except Exception as exc:  # noqa: BLE001 - surface storage failures in the UI
        logger.warning("Ride feedback persistence failed: %s", exc)
        st.error("Feedback could not be saved. Check the local data directory and retry.")
        return

    synced = score_ride_feedback(
        ride.get("trace_id"),
        verdict_accuracy=float(feedback["verdict_accuracy"]),
        user_rating=int(feedback["rating"]),
    )
    if synced:
        mark_scores_synced(ride_id, True, user_id=user_id)
        st.success("Feedback saved and linked to the original planner trace.")
    else:
        st.success("Feedback saved locally.")


def _delete_ride_from_log(ride_id: int) -> None:
    """Delete a ride from the local log and clear now-stale UI state."""
    try:
        deleted = delete_ride(ride_id, user_id=_current_user_id())
    except Exception as exc:  # noqa: BLE001 - surface storage failures in the UI
        logger.warning("Ride log deletion failed: %s", exc)
        st.session_state["ride_log_action_error"] = (
            "The ride could not be deleted. Check the local data directory and retry."
        )
        return
    if not deleted:
        st.session_state["ride_log_action_error"] = "This ride no longer exists."
        return
    st.session_state.pop("ride_log_selector", None)
    st.session_state.pop("ride_log_export_all", None)
    st.session_state["ride_log_notice"] = "Ride deleted."


def render_ride_log_tab() -> None:
    section_intro(
        "Ride Log",
        "Reopen a planned mission and record how the ride actually went.",
    )
    action_error = st.session_state.pop("ride_log_action_error", None)
    if action_error:
        st.error(str(action_error))
    notice = st.session_state.pop("ride_log_notice", None)
    if notice:
        st.success(str(notice))
    user_id = _current_user_id()
    try:
        rides = list_rides(user_id=user_id)
    except Exception as exc:  # noqa: BLE001 - the page must still render
        logger.warning("Ride log could not be read: %s", exc)
        st.error("The ride log could not be opened. Check the local data directory and retry.")
        return

    if not rides:
        render_empty_state(
            "No planned rides yet",
            "Generate a mission in Chat Planner to start your ride log.",
        )
        return

    labels = {_ride_label(ride): int(ride["id"]) for ride in rides}
    selected_label = st.selectbox("Saved ride", options=list(labels), key="ride_log_selector")
    ride = get_ride(labels[str(selected_label)], user_id=user_id)
    if ride is None:
        st.warning("This ride is no longer available. Select another saved ride.")
        return

    location = str(ride.get("location_name") or "Saved ride")
    created = str(ride.get("created_at") or "")[:10]
    bike = str(ride.get("bike_type") or "bike")
    verdict = ride.get("verdict")
    details = f"Planned {created} · {bike}"
    if verdict:
        details += f" · Go/No-Go {verdict}"
    st.markdown(f"### {location}")
    st.caption(details)

    result = ride.get("result") or {}
    ride_id = int(ride["id"])
    export_ride_payload = get_ride_export(ride_id, user_id=user_id) or ride
    export_col, archive_col, delete_col = st.columns([1.1, 1.1, 0.9])
    with export_col:
        st.download_button(
            "Export this ride (JSON)",
            data=json.dumps(export_ride_payload, indent=2, ensure_ascii=False, default=str),
            file_name=f"bikescout-ride-{ride_id}.json",
            mime="application/json",
            key=f"ride_log_export_{ride_id}",
        )
    with archive_col:
        archive = st.session_state.get("ride_log_export_all")
        if archive:
            st.download_button(
                "Download all rides",
                data=archive,
                file_name="bikescout-rides.json",
                mime="application/json",
                key="ride_log_export_all_download",
            )
            if st.button("Rebuild archive", key="ride_log_rebuild_export"):
                st.session_state.pop("ride_log_export_all", None)
        else:
            with st.popover("Export all rides"):
                st.caption("Build a JSON archive of the saved log (up to 500 rides).")
                if st.button("Prepare archive", key="ride_log_prepare_export"):
                    st.session_state["ride_log_export_all"] = json.dumps(
                        export_rides(user_id=user_id),
                        indent=2,
                        ensure_ascii=False,
                        default=str,
                    )
    with delete_col:
        with st.popover("Delete ride"):
            st.warning("Delete this ride and its feedback? This cannot be undone.")
            st.button(
                "Confirm delete",
                type="primary",
                key=f"ride_log_delete_{ride_id}",
                on_click=_delete_ride_from_log,
                args=(ride_id,),
            )

    if not isinstance(result, dict) or not result.get("info"):
        st.warning("This ride snapshot has no route details to display.")
    else:
        reset_climb_profile_state()
        render_route_results(result)

    _render_ride_feedback_form(ride)


def render_gpx_tab() -> None:
    section_intro(
        "GPX tactical audit",
        "Analyze an existing GPX with rider metrics, weather planning, climbs, and performance simulation.",
    )
    ors_available = _ors_api_key_available()
    if not ors_available:
        st.warning(ORS_KEY_REQUIRED_MESSAGE)
    st.caption(
        "Ideal for reviewing a route you already have before race day or a big weekend ride."
    )

    with st.form("gpx_audit_form"):
        gpx_url = st.text_input(
            "GPX source (URL or local path)",
            placeholder="https://.../route.gpx or /path/to/route.gpx",
        )

        st.markdown("### Rider & bike setup")
        col1, col2, col3 = st.columns(3)
        with col1:
            activity_type = cast(Literal["road", "mtb"], st.selectbox("Type", ["road", "mtb"]))
            rider_gender = cast(
                Literal["male", "female"], st.selectbox("Gender", ["male", "female"])
            )
        with col2:
            rider_weight_kg = st.number_input(
                "Rider weight (kg)", min_value=40.0, max_value=130.0, value=75.0, step=0.5
            )
            bike_weight_kg = st.number_input(
                "Bike weight (kg)", min_value=5.0, max_value=30.0, value=8.5, step=0.1
            )
        with col3:
            rider_fitness_level = cast(
                Literal["beginner", "intermediate", "pro"],
                st.selectbox("Fitness level", ["beginner", "intermediate", "pro"], index=1),
            )
            pro_intensity = st.slider(
                "Intensity factor", min_value=1.0, max_value=2.0, value=1.3, step=0.1
            )

        st.markdown("### Weather planning")
        col4, col5 = st.columns(2)
        with col4:
            sweat_profile = cast(
                Literal["low", "standard", "high", "extreme"],
                st.selectbox("Sweat profile", ["low", "standard", "high", "extreme"], index=1),
            )
        with col5:
            target_date = st.date_input(
                "Analysis date",
                value=get_default_analysis_date(),
                min_value=get_default_analysis_date(),
                max_value=get_max_analysis_date(),
                key="gpx_target_date",
                help="Default: tomorrow. Max: 5 days ahead for reliable forecast.",
            )
            c_start, c_end = st.columns(2)
            with c_start:
                start_hour = st.number_input("Start hour", min_value=0, max_value=23, value=8)
            with c_end:
                end_hour = st.number_input("End hour", min_value=0, max_value=23, value=14)

        report = st.toggle("Generate PDF report", value=False)
        submitted = st.form_submit_button(
            "Run GPX analysis", type="primary", disabled=not ors_available
        )

    if submitted:
        if not gpx_url:
            st.error("The GPX source is required.")
            return

        with st.spinner("Analyzing GPX track..."):
            try:
                str_target_date = target_date.strftime("%Y-%m-%d")
                result = analyze_gpx_track(
                    gpx_url=gpx_url,
                    rider_weight_kg=rider_weight_kg,
                    rider_gender=rider_gender,
                    rider_fitness_level=rider_fitness_level,
                    sweat_profile=sweat_profile,
                    bike_weight_kg=bike_weight_kg,
                    pro_intensity=pro_intensity,
                    activity_type=activity_type,
                    target_date=str_target_date,
                    start_hour=start_hour,
                    end_hour=end_hour,
                    report=report,
                )

                res_data = cast(
                    dict[str, Any],
                    result.model_dump() if hasattr(result, "model_dump") else result,
                )
                st.success("GPX analysis completed.")

                track_metrics = res_data.get("track_metrics", {})
                if track_metrics:
                    g1, g2, g3 = st.columns(3)
                    with g1:
                        metric_card(
                            "Distance", f"{track_metrics.get('distance_km')} km", "📏", "#38bdf8"
                        )
                    with g2:
                        metric_card(
                            "Elevation gain",
                            f"+{track_metrics.get('total_ascent')} m",
                            "⛰️",
                            "#a78bfa",
                        )
                    with g3:
                        metric_card(
                            "Max altitude", f"{track_metrics.get('max_altitude')} m", "🏔️", "#22c55e"
                        )

                planning = res_data.get("planning_tools", {})
                weather = planning.get("weather_forecast", {})
                if weather:
                    with st.expander("Weather forecast", expanded=True):
                        advice = weather.get("safety_advice", {}) or {}
                        if advice:
                            st.info(
                                f"**{advice.get('status', 'Safety')}** — {advice.get('message', '')}"
                            )
                        reference = weather.get("reference_conditions", {}) or {}
                        condition = reference.get("condition")
                        if condition:
                            st.caption(
                                f"Reference conditions at "
                                f"{reference.get('reference_hour_local', 'the selected hour')}: "
                                f"{condition}."
                            )
                        reference_provenance = _reference_conditions_caption(reference)
                        if reference_provenance:
                            st.caption(reference_provenance)
                        peak_condition = advice.get("condition_at_peak_risk")
                        if peak_condition:
                            st.caption(f"Peak-risk hour: {peak_condition}.")

                climbs = res_data.get("climb_analysis", [])
                if climbs:
                    with st.expander("Climb analysis"):
                        climb_df = []
                        for c in climbs:
                            row = {
                                "Start (km)": c["km_start"],
                                "Length (km)": c["dist_km"],
                                "Grade (%)": c["avg_grade"],
                                "Cat": c["category"],
                            }
                            if c.get("category_system"):
                                row["System"] = c["category_system"]
                            climb_df.append(row)
                        st.table(climb_df)
                        climb_system = next(
                            (c.get("category_system") for c in climbs if c.get("category_system")),
                            None,
                        )
                        if climb_system:
                            st.caption(
                                f"Classification: {climb_system} — "
                                "BikeScout heuristic, not official UCI categorization."
                            )

                sims = res_data.get("performance_simulation", [])
                if sims:
                    with st.expander("Performance simulation"):
                        sim_df = []
                        for s in sims:
                            row = {
                                "Sector": s["climb"].split("@")[0].strip(),
                                "VAM": s["est_vam"],
                                "W/kg": s["target_wkg"],
                                "Time (min)": s["est_time_min"],
                            }
                            if s.get("confidence"):
                                row["Confidence"] = s["confidence"]
                            sim_df.append(row)
                        st.dataframe(sim_df, hide_index=True)
                        simulation_basis = next(
                            (s.get("simulation_basis") for s in sims if s.get("simulation_basis")),
                            None,
                        )
                        if simulation_basis:
                            st.caption(simulation_basis)

                report_path = res_data.get("report_path")
                report_uri = res_data.get("mcp_resource_uri_report")
                if report_uri:
                    st.caption(f"Report MCP resource: `{report_uri}`")
                if report_path and os.path.exists(report_path):
                    with open(report_path, "rb") as file:
                        st.download_button(
                            label="Download tactical PDF report",
                            data=file,
                            file_name=os.path.basename(report_path),
                            mime="application/pdf",
                            type="primary",
                        )

            except Exception as e:
                st.error(f"Error while parsing GPX: {e}")


def main() -> None:
    init_session_state()
    inject_global_styles()
    inject_component_styles()

    user = _require_auth()

    selection = render_sidebar()
    with st.sidebar:
        st.divider()
        st.caption(f"Signed in as {user['username']}")
        if st.button("Sign out", key="auth_sign_out"):
            _sign_out()
    render_rider_knowledge_panel(user)
    _sync_ors_api_key_from_ui()

    if selection.is_remote:
        llm = load_remote_llm(selection)
        provider = REMOTE_PROVIDERS.get(selection.provider)
        provider_label = provider.label if provider else "the selected provider"
        llm_hint = (
            f"Configure the {provider_label} API key and model in the sidebar "
            "to use the chat planner."
        )
        model_label = selection.trace_name
    else:
        llm = (
            load_llm(selection.name, selection.n_gpu_layers)
            if os.path.exists(get_local_model_path(selection.name))
            else None
        )
        llm_hint = "Local model not available. Download a model from the sidebar first."
        model_label = selection.name

    tab_options = ["Plan a Ride", "Chat Planner", "GPX Audit", "Ride Log"]

    redirect_tab = st.session_state.get("pending_tab_redirect")
    if redirect_tab in tab_options:
        st.session_state["workspace_tab_selector"] = redirect_tab
        st.session_state["current_tab"] = redirect_tab
        st.session_state["pending_tab_redirect"] = None

    current_tab = st.radio(
        "Workspace",
        tab_options,
        horizontal=True,
        key="workspace_tab_selector",
        label_visibility="collapsed",
    )

    st.session_state["current_tab"] = current_tab

    if current_tab == "Plan a Ride":
        render_plan_tab()
    elif current_tab == "Chat Planner":
        render_chat_tab(llm, model_label, llm_hint)
    elif current_tab == "GPX Audit":
        render_gpx_tab()
    else:
        render_ride_log_tab()


if __name__ == "__main__":
    main()
