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

import logging
import math
import os
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import streamlit as st

SESSION_ID_KEY = "langfuse_session_id"
ENABLED_ENV = "BIKESCOUT_LANGFUSE_ENABLED"
TRACE_NAME = "handle-chat-turn"
GENERATION_NAME = "generate-tactical-response"
NORMALIZATION_NAME = "normalize-intent"
TOOL_NAME = "trail_scout_simple"
DECISION_NAME = "ride-decision"

SENSITIVE_KEYS = frozenset(
    {
        "ors_api_key",
        "langfuse_secret_key",
        "gender",
        "weight_kg",
        "sweat_rate_ml_per_hour",
        "battery_wh",
        "motor_power_limit_w",
    }
)
COORDINATE_KEYS = frozenset(
    {"latitude", "longitude", "dest_latitude", "dest_longitude", "lat", "lon"}
)
MAX_TEXT_LENGTH = 500
DEFAULT_SCORE_COMMENT = "Derived deterministically from the chat-turn payloads."

logger = logging.getLogger(__name__)


class GenerationRecorder:
    """Mutable holder for the LLM output and token usage of one generation."""

    def __init__(self) -> None:
        self.output: str | None = None
        self.usage: dict[str, int] | None = None


class ToolRecorder:
    """Mutable holder for the output of one tool observation."""

    def __init__(self) -> None:
        self.output: Any = None


class TurnTrace:
    """No-op trace used when Langfuse observability is disabled."""

    trace_id: str | None = None

    @contextmanager
    def llm_generation(self, model: str, input_data: Any) -> Iterator[GenerationRecorder]:
        """Yield a recorder without emitting a generation observation."""
        yield GenerationRecorder()

    @contextmanager
    def tool_call(self, name: str, args: Any) -> Iterator[ToolRecorder]:
        """Yield a recorder without emitting a tool observation."""
        yield ToolRecorder()

    def record_normalization(
        self, raw_args: Mapping[str, Any], effective_args: Mapping[str, Any]
    ) -> None:
        """Ignore intent-normalization metadata."""
        return None

    def record_decision(self, *, warnings: Any, gonogo: Any, gonogo_error: str | None) -> None:
        """Ignore warnings and Go/No-Go metadata."""
        return None

    def set_output(self, output: Any) -> None:
        """Ignore the final trace output."""
        return None

    def close(self) -> None:
        """Nothing to emit."""
        return None


class _LangfuseTurn(TurnTrace):
    """TurnTrace backed by Langfuse observations."""

    def __init__(self, session_id: str, user_input: str, model_name: str) -> None:
        self.session_id = session_id
        self.user_input = user_input
        self.model_name = model_name
        self.root: Any | None = None
        self.trace_id: str | None = None
        self.normalization_metrics: dict[str, Any] | None = None
        self.effective_args: Mapping[str, Any] | None = None
        self.tool_output: Any = None
        self.decision: dict[str, Any] | None = None
        self.tool_succeeded: bool | None = None

    def bind(self, root: Any) -> None:
        """Attach the root observation used for output and quality scores."""
        self.root = root

    @contextmanager
    def llm_generation(self, model: str, input_data: Any) -> Iterator[GenerationRecorder]:
        """Record the local model call as a generation with its token usage."""
        client = _get_client()
        with client.start_as_current_observation(
            as_type="generation",
            name=GENERATION_NAME,
            model=model,
            input=sanitize(input_data),
        ) as generation:
            recorder = GenerationRecorder()
            yield recorder
            update: dict[str, Any] = {"output": recorder.output or ""}
            usage = langfuse_usage(recorder.usage)
            if usage:
                update["usage_details"] = usage
            generation.update(**update)

    @contextmanager
    def tool_call(self, name: str, args: Any) -> Iterator[ToolRecorder]:
        """Record the mission tool call as a child of the current turn."""
        client = _get_client()
        with client.start_as_current_observation(
            as_type="tool",
            name=TOOL_NAME,
            input=sanitize(args),
            metadata={"requested_name": name},
        ) as tool:
            recorder = ToolRecorder()
            yield recorder
            self.tool_output = recorder.output
            self.tool_succeeded = (
                isinstance(recorder.output, dict) and recorder.output.get("status") == "Success"
            )
            tool.update(output=sanitize(recorder.output or {}))

    def record_normalization(
        self, raw_args: Mapping[str, Any], effective_args: Mapping[str, Any]
    ) -> None:
        """Record raw versus effective tool arguments and the resulting diff."""
        self.effective_args = dict(effective_args)
        self.normalization_metrics = argument_differences(raw_args, effective_args)
        client = _get_client()
        with client.start_as_current_observation(
            as_type="span",
            name=NORMALIZATION_NAME,
            input={"raw_args": sanitize(raw_args)},
            output={
                "effective_args": sanitize(effective_args),
                "differences": self.normalization_metrics,
            },
            metadata={"model": self.model_name},
        ):
            pass

    def record_decision(self, *, warnings: Any, gonogo: Any, gonogo_error: str | None) -> None:
        """Record the warnings and Go/No-Go outcome of the same mission turn."""
        self.decision = decision_summary(warnings, gonogo, gonogo_error)
        client = _get_client()
        with client.start_as_current_observation(
            as_type="span",
            name=DECISION_NAME,
            input={"warnings": sanitize(warnings)},
            output=sanitize(self.decision),
        ):
            pass

    def set_output(self, output: Any) -> None:
        """Set the root observation output, which becomes the Langfuse trace output."""
        if self.root is None:
            return
        payload = sanitize(output)
        if self.decision is not None:
            if isinstance(payload, dict):
                payload = {**payload, "decision": sanitize(self.decision)}
            else:
                payload = {"briefing": payload, "decision": sanitize(self.decision)}
        self.root.update(output=payload)

    def close(self) -> None:
        """Emit deterministic quality scores for normalization, route and ride decision."""
        if self.root is None:
            return
        metrics = self.normalization_metrics or {}
        decision = self.decision or {}
        scores: list[tuple[str, float | str, str, str]] = []
        if metrics:
            scores.extend(
                [
                    (
                        "normalization_override_count",
                        float(metrics["override_count"]),
                        "NUMERIC",
                        DEFAULT_SCORE_COMMENT,
                    ),
                    (
                        "normalization_required_args",
                        1.0 if metrics["effective_has_required"] else 0.0,
                        "NUMERIC",
                        DEFAULT_SCORE_COMMENT,
                    ),
                ]
            )
        check = distance_target_check(self.effective_args, self.tool_output)
        if check is not None:
            scores.append(
                (
                    "distance_target_match",
                    1.0 if check["match"] else 0.0,
                    "NUMERIC",
                    (
                        f"Reported {check['reported_km']:g} km for a "
                        f"{check['target_km']:g} km target; allowed "
                        f"{check['lower_km']:g}-{check['upper_km']:g} km "
                        f"({check['deviation_percent']:+.1f}% deviation)."
                    ),
                )
            )
        if decision:
            scores.append(
                (
                    "ride_warning_count",
                    float(decision["warning_count"]),
                    "NUMERIC",
                    DEFAULT_SCORE_COMMENT,
                )
            )
            if decision["verdict"]:
                scores.append(
                    (
                        "ride_verdict",
                        str(decision["verdict"]),
                        "CATEGORICAL",
                        DEFAULT_SCORE_COMMENT,
                    )
                )
        quality = interaction_quality(self.normalization_metrics, decision, self.tool_succeeded)
        if quality is not None:
            scores.append(("interaction_quality", quality, "NUMERIC", DEFAULT_SCORE_COMMENT))
        if not scores:
            return
        client = _get_client()
        trace_id = client.get_current_trace_id()
        if not trace_id:
            return
        for name, value, data_type, comment in scores:
            try:
                client.create_score(
                    trace_id=trace_id,
                    name=name,
                    value=value,
                    data_type=data_type,
                    comment=comment,
                )
            except Exception as exc:
                logger.warning("Langfuse score %s failed: %s", name, exc)


def is_enabled() -> bool:
    """Return whether tracing may run with the configured credentials, flag and extra."""
    flag = os.getenv(ENABLED_ENV, "1").strip().lower()
    if flag in {"0", "false", "no", "off"}:
        return False
    if not (os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY")):
        return False
    return _langfuse_available()


def _langfuse_available() -> bool:
    """Return whether the optional observability extra is installed."""
    try:
        import langfuse  # noqa: F401 - availability check only
    except ImportError:
        return False
    return True


def _client_or_none() -> Any | None:
    """Return the Langfuse client, or None when it cannot be initialized."""
    try:
        return _get_client()
    except Exception as exc:  # noqa: BLE001 - observability must not break planning
        logger.warning("Langfuse client unavailable, tracing disabled: %s", exc)
        return None


def get_or_create_session_id() -> str:
    """Return the ephemeral Streamlit session ID used to group Langfuse turns."""
    current = st.session_state.get(SESSION_ID_KEY)
    if not current:
        current = uuid.uuid4().hex
        st.session_state[SESSION_ID_KEY] = current
    return str(current)


def sanitize(value: Any) -> Any:
    """Strip personal fields, coarsen coordinates and truncate text before export."""
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            if key.lower() in SENSITIVE_KEYS:
                continue
            if (
                key.lower() in COORDINATE_KEYS
                and isinstance(item, (int, float))
                and not isinstance(item, bool)
            ):
                cleaned[key] = round(float(item), 2)
            else:
                cleaned[key] = sanitize(item)
        return cleaned
    if isinstance(value, (list, tuple, set)):
        return [sanitize(item) for item in value]
    if isinstance(value, str):
        return value[:MAX_TEXT_LENGTH]
    return value


def langfuse_usage(usage: Mapping[str, int] | None) -> dict[str, int]:
    """Map LangChain token counters to exclusive Langfuse usage buckets."""
    if not usage:
        return {}
    buckets = {
        "input": usage.get("input_tokens", 0),
        "output": usage.get("output_tokens", 0),
    }
    result = {name: int(count) for name, count in buckets.items() if count > 0}
    total = usage.get("total_tokens", 0)
    if total > 0:
        result["total"] = int(total)
    return result


def argument_differences(
    raw_args: Mapping[str, Any], effective_args: Mapping[str, Any]
) -> dict[str, Any]:
    """Compare LLM-produced arguments with the arguments actually sent to the tool."""
    raw_keys = {str(key) for key in raw_args if str(key).lower() not in SENSITIVE_KEYS}
    effective_keys = {str(key) for key in effective_args if str(key).lower() not in SENSITIVE_KEYS}
    overridden = sorted(
        key for key in raw_keys & effective_keys if raw_args.get(key) != effective_args.get(key)
    )
    location_ready = {"latitude", "longitude"}.issubset(effective_keys)
    route_ready = "total_length_km" in effective_keys or {
        "dest_latitude",
        "dest_longitude",
    }.issubset(effective_keys)
    return {
        "overridden_keys": overridden,
        "override_count": len(overridden),
        "added_keys": sorted(effective_keys - raw_keys),
        "removed_keys": sorted(raw_keys - effective_keys),
        "effective_has_required": location_ready and route_ready,
    }


def distance_target_check(
    effective_args: Mapping[str, Any] | None,
    tool_output: Any,
) -> dict[str, Any] | None:
    """Compare a reported round-trip distance with the requested target.

    Returns ``None`` for A→B missions, failed tool calls or missing numbers, so
    no misleading score is emitted. The tolerance mirrors the routing service:
    ``total_length_km ± distance_flex_percent`` with the percentage clamped to
    0–30. The result is measured from payloads, not inferred by the LLM.
    """
    if not isinstance(effective_args, Mapping) or not isinstance(tool_output, Mapping):
        return None

    def finite_float(value: Any) -> float | None:
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    target_km = finite_float(effective_args.get("total_length_km"))
    info = tool_output.get("info")
    reported_km = finite_float(info.get("distance_km") if isinstance(info, Mapping) else None)
    if target_km is None or target_km <= 0 or reported_km is None or reported_km <= 0:
        return None

    flex_value = finite_float(effective_args.get("distance_flex_percent"))
    flex_percent = max(0, min(30, int(flex_value) if flex_value is not None else 10))
    delta_km = target_km * flex_percent / 100.0
    lower_km, upper_km = target_km - delta_km, target_km + delta_km
    return {
        "match": lower_km <= reported_km <= upper_km,
        "target_km": round(target_km, 2),
        "reported_km": round(reported_km, 2),
        "lower_km": round(lower_km, 2),
        "upper_km": round(upper_km, 2),
        "deviation_percent": round((reported_km - target_km) / target_km * 100.0, 1),
    }


def interaction_quality(
    metrics: Mapping[str, Any] | None,
    decision: Mapping[str, Any] | None,
    tool_succeeded: bool | None,
) -> float | None:
    """Return a 0-1 composite quality score, or None before the tool dispatch.

    Weights: argument accuracy 0.35, required arguments 0.25, tool success 0.30,
    verdict availability 0.10. GO, CAUTION and NO-GO are all valid outcomes and
    are never ranked: a correct NO-GO is a good interaction. Warning counts are
    likewise not penalized, because a truthful advisory is useful information.
    The truthfulness of a verdict needs ground truth from outside this trace.
    """
    if not metrics:
        return None
    override_factor = 1.0 - min(int(metrics["override_count"]), 3) / 3
    required_factor = 1.0 if metrics["effective_has_required"] else 0.0
    tool_factor = 1.0 if tool_succeeded else 0.0
    verdict = decision.get("verdict") if decision else None
    verdict_factor = 1.0 if str(verdict) in {"GO", "CAUTION", "NO-GO"} else 0.0
    score = (
        0.35 * override_factor + 0.25 * required_factor + 0.30 * tool_factor + 0.10 * verdict_factor
    )
    return round(max(0.0, min(1.0, score)), 2)


def decision_summary(warnings: Any, gonogo: Any, gonogo_error: str | None) -> dict[str, Any]:
    """Summarize mission warnings and the Go/No-Go verdict without raw payloads."""
    warning_list = warnings if isinstance(warnings, list) else []
    planner = gonogo.get("planner_report") if isinstance(gonogo, dict) else None
    verdict = planner.get("verdict") if isinstance(planner, dict) else None
    return {
        "warning_count": len(warning_list),
        "warnings": [str(item)[:MAX_TEXT_LENGTH] for item in warning_list],
        "verdict": str(verdict)[:MAX_TEXT_LENGTH] if verdict else None,
        "gonogo_error": str(gonogo_error)[:MAX_TEXT_LENGTH] if gonogo_error else None,
    }


def _get_client() -> Any:
    """Import and return the lazy Langfuse singleton client."""
    from langfuse import get_client

    return get_client()


@contextmanager
def _propagate(session_id: str, model_name: str) -> Iterator[None]:
    """Apply session and model attributes to every observation in the turn."""
    from langfuse import propagate_attributes

    with propagate_attributes(
        session_id=session_id,
        tags=["chat-planner"],
        metadata={"model": model_name},
    ):
        yield


@contextmanager
def turn_trace(session_id: str, user_input: str, model_name: str) -> Iterator[TurnTrace]:
    """Open one Langfuse trace for a chat turn, or a no-op trace when disabled."""
    if not is_enabled():
        yield TurnTrace()
        return

    client = _client_or_none()
    if client is None:
        yield TurnTrace()
        return
    with client.start_as_current_observation(
        as_type="span",
        name=TRACE_NAME,
        input=sanitize(user_input),
    ) as root:
        recorder = _LangfuseTurn(session_id, user_input, model_name)
        recorder.bind(root)
        try:
            recorder.trace_id = client.get_current_trace_id() or None
        except Exception as exc:  # noqa: BLE001 - tracing must not break the turn
            logger.warning("Langfuse trace id unavailable: %s", exc)
        with _propagate(session_id, model_name):
            try:
                yield recorder
            finally:
                recorder.close()


def score_ride_feedback(
    trace_id: str | None,
    *,
    verdict_accuracy: float,
    user_rating: int,
) -> bool:
    """Attach post-ride feedback scores to the original plan trace.

    Post-ride truth cannot be inferred from the chat trace itself, so the
    external feedback row is the source of these scores. Returns ``True`` only
    when at least one score was accepted by Langfuse.
    """
    if not trace_id or not is_enabled():
        return False
    client = _client_or_none()
    if client is None:
        return False
    scores = (
        (
            "verdict_accuracy",
            round(max(0.0, min(1.0, float(verdict_accuracy))), 2),
            "Post-ride route-fit score supplied by the rider.",
        ),
        (
            "user_rating",
            max(1.0, min(5.0, float(user_rating))),
            "Overall 1-5 rating supplied by the rider after the ride.",
        ),
    )
    sent = False
    for name, value, comment in scores:
        try:
            client.create_score(
                trace_id=trace_id,
                name=name,
                value=value,
                data_type="NUMERIC",
                comment=comment,
            )
            sent = True
        except Exception as exc:  # noqa: BLE001 - feedback must not break the UI
            logger.warning("Langfuse score %s failed: %s", name, exc)
    return sent
