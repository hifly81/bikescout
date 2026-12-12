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
from typing import Any

import pytest
import requests
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from bikescout.app_llm import (
    OPENROUTER_FREE_ROUTER,
    PLACEHOLDER_ASSISTANT,
    REMOTE_PROVIDERS,
    LlamaChatModel,
    LlmSelection,
    RemoteChatModel,
    RemoteLlmError,
    build_tactical_chain,
    fetch_remote_models,
    filter_free_models,
    generate_tactical_response,
    load_remote_llm,
    to_langchain_messages,
)


class StubLlama:
    """Minimal llama-cpp backend that records the options used for each call."""

    def __init__(self, content: str, usage: dict[str, int] | None = None):
        self.content = content
        self.usage = usage
        self.calls: list[dict[str, Any]] = []

    def create_chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        response: dict[str, Any] = {"choices": [{"message": {"content": self.content}}]}
        if self.usage is not None:
            response["usage"] = self.usage
        return response


def _model(backend: StubLlama, **kwargs: Any) -> LlamaChatModel:
    return LlamaChatModel(llm=backend, **kwargs)


class TestLlamaChatModel:
    def test_maps_roles_and_strips_completion_content(self):
        backend = StubLlama('  {"briefing": "ok"}  ')
        result = _model(backend).invoke(
            [
                SystemMessage(content="system rules"),
                HumanMessage(content="a ride"),
                AIMessage(content="previous answer"),
            ]
        )
        assert result.content == '{"briefing": "ok"}'
        assert backend.calls[0]["messages"] == [
            {"role": "system", "content": "system rules"},
            {"role": "user", "content": "a ride"},
            {"role": "assistant", "content": "previous answer"},
        ]

    def test_passes_generation_options_and_structured_response(self):
        backend = StubLlama("{}")
        schema = {"type": "json_object", "schema": {"type": "object"}}
        model = _model(
            backend,
            temperature=0.0,
            max_tokens=1024,
            response_format=schema,
        )
        model.invoke([HumanMessage(content="hi")])
        call = backend.calls[0]
        assert call["temperature"] == 0.0
        assert call["max_tokens"] == 1024
        assert call["response_format"] == schema

    def test_with_response_format_returns_a_new_model(self):
        backend = StubLlama("{}")
        model = _model(backend)
        bound = model.with_response_format({"type": "json_object"})
        assert model.response_format is None
        assert bound.response_format == {"type": "json_object"}
        assert bound.llm is model.llm

    def test_forwards_stop_sequences(self):
        backend = StubLlama("{}")
        _model(backend).invoke([HumanMessage(content="hi")], stop=["END"])
        assert backend.calls[0]["stop"] == ["END"]


class TestHistoryConversion:
    def test_drops_placeholder_and_keeps_recent_messages(self):
        history = [
            {"role": "assistant", "content": PLACEHOLDER_ASSISTANT},
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "answer"},
            {"role": "user", "content": "second"},
            {"role": "user", "content": "third"},
        ]
        messages = to_langchain_messages(history, limit=3)
        assert [str(message.content) for message in messages] == [
            "answer",
            "second",
            "third",
        ]
        assert [message.type for message in messages] == ["ai", "human", "human"]

    def test_keeps_system_messages_as_system_role(self):
        messages = to_langchain_messages([{"role": "system", "content": "rules"}])
        assert messages == [SystemMessage(content="rules")]


class TestTacticalChain:
    def test_keeps_json_braces_literal_in_system_prompt(self):
        backend = StubLlama("done")
        system_prompt = 'Mission snapshot: {"location_name": "Trento"}'
        chain = build_tactical_chain(_model(backend), system_prompt)
        result = chain.invoke({"chat_history": [HumanMessage(content="plan a ride")]})
        assert result == "done"
        assert backend.calls[0]["messages"][0] == {
            "role": "system",
            "content": system_prompt,
        }
        assert backend.calls[0]["messages"][1] == {
            "role": "user",
            "content": "plan a ride",
        }


class TestGenerateTacticalResponse:
    def test_returns_stripped_llm_content(self):
        llm = StubLlama('  {"briefing": "ok", "can_execute": false, "tool": null}  ')
        result = generate_tactical_response(
            [{"role": "user", "content": "45 km loop near Trento"}], _model(llm)
        )
        assert result == '{"briefing": "ok", "can_execute": false, "tool": null}'

    def test_system_prompt_states_identity_and_json_contract(self):
        llm = StubLlama("{}")
        generate_tactical_response([{"role": "user", "content": "a ride"}], _model(llm))
        system = llm.calls[0]["messages"][0]
        assert system["role"] == "system"
        assert "You are BikeScout Tactical AI." in system["content"]
        assert "Return ONLY valid JSON" in system["content"]

    def test_system_prompt_documents_intent_mapping_rules(self):
        llm = StubLlama("{}")
        generate_tactical_response([{"role": "user", "content": "a ride"}], _model(llm))
        system = llm.calls[0]["messages"][0]["content"]
        assert 'Infer bike_type="mtb"' in system
        assert "very hard/extreme=5" in system
        assert "explicitly requested include_* flag" in system
        assert "mostly MTB singletrack" in system
        assert "Never translate proper names" in system

    def test_user_messages_reach_the_llm(self):
        llm = StubLlama("{}")
        generate_tactical_response(
            [{"role": "user", "content": "Ride plan near Trento please"}], _model(llm)
        )
        assert "Ride plan near Trento please" in llm.calls[0]["messages"][1]["content"]

    def test_mission_context_is_included_in_system_prompt(self):
        llm = StubLlama("{}")
        generate_tactical_response(
            [], _model(llm), mission_context={"location_name": "Trento", "bike_type": "mtb"}
        )
        system = llm.calls[0]["messages"][0]["content"]
        assert "ACTIVE MISSION" in system
        assert '"location_name": "Trento"' in system

    def test_rider_knowledge_is_included_and_explicit_requests_win(self):
        llm = StubLlama("{}")
        generate_tactical_response(
            [],
            _model(llm),
            rider_knowledge="- Preferred difficulty: 3/5",
        )
        system = llm.calls[0]["messages"][0]["content"]
        assert "RIDER KNOWLEDGE" in system
        assert "- Preferred difficulty: 3/5" in system
        assert "Never override a value the user states explicitly" in system

    def test_excludes_placeholder_assistant_messages(self):
        llm = StubLlama("{}")
        messages = [
            {"role": "user", "content": "first question"},
            {
                "role": "assistant",
                "content": "Connection established. Provide input...",
            },
            {"role": "assistant", "content": "real answer"},
        ]
        generate_tactical_response(messages, _model(llm))
        contents = [m["content"] for m in llm.calls[0]["messages"]]
        assert "Connection established. Provide input..." not in contents
        assert "first question" in contents
        assert "real answer" in contents

    def test_limits_history_to_last_six_messages(self):
        llm = StubLlama("{}")
        messages = [{"role": "user", "content": f"message {i}"} for i in range(10)]
        generate_tactical_response(messages, _model(llm))
        history = llm.calls[0]["messages"][1:]
        assert [m["content"] for m in history] == [f"message {i}" for i in range(4, 10)]

    def test_uses_json_schema_and_temperature_zero(self):
        llm = StubLlama("{}")
        generate_tactical_response([{"role": "user", "content": "hi"}], _model(llm))
        call = llm.calls[0]
        assert call["temperature"] == 0.0
        assert call["max_tokens"] == 1024
        assert call["response_format"]["type"] == "json_object"
        properties = call["response_format"]["schema"]["properties"]
        assert "briefing" in properties
        assert "can_execute" in properties
        assert "tool" in properties
        args = properties["tool"]["anyOf"][0]["properties"]["args"]["properties"]
        assert args["complexity"]["minimum"] == 1
        assert args["complexity"]["maximum"] == 5
        assert args["profile"]["enum"] == [
            "cycling-mountain",
            "cycling-road",
            "cycling-regular",
            "cycling-electric",
        ]
        assert args["weather_window_start_hour"]["minimum"] == 0
        assert args["weather_window_start_hour"]["maximum"] == 23
        assert args["weather_window_end_hour"]["minimum"] == 0
        assert args["weather_window_end_hour"]["maximum"] == 23

    def test_captures_token_usage_in_sink(self):
        llm = StubLlama(
            "{}",
            usage={
                "prompt_tokens": 120,
                "completion_tokens": 30,
                "total_tokens": 150,
            },
        )
        usage_sink: dict[str, int] = {}
        generate_tactical_response(
            [{"role": "user", "content": "hi"}], _model(llm), usage_sink=usage_sink
        )
        assert usage_sink == {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150}


class FakeResponse:
    """Minimal requests response double for cloud provider calls."""

    def __init__(
        self,
        status_code: int = 200,
        payload: Any = None,
        text: str = "",
        json_error: bool = False,
    ):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self._json_error = json_error

    def json(self) -> Any:
        if self._json_error:
            raise ValueError("not json")
        return self._payload


def _remote_model(**kwargs: Any) -> RemoteChatModel:
    defaults: dict[str, Any] = {
        "provider": "openrouter",
        "model_id": "openai/gpt-5.4-mini",
        "api_key": "sk-test-secret",
        "base_url": "https://openrouter.ai/api/v1",
    }
    defaults.update(kwargs)
    return RemoteChatModel(**defaults)


class TestRemoteProviders:
    def test_builtin_providers_expose_openai_compatible_endpoints(self):
        assert REMOTE_PROVIDERS["openrouter"].base_url == "https://openrouter.ai/api/v1"
        assert REMOTE_PROVIDERS["opencode"].base_url == ("https://opencode.ai/inference/openai/v1")
        assert REMOTE_PROVIDERS["custom"].base_url == ""

    def test_selection_trace_name_includes_provider(self):
        selection = LlmSelection(
            backend="remote",
            name="openai/gpt-5.4-mini",
            provider="openrouter",
            model_id="openai/gpt-5.4-mini",
        )
        assert selection.is_remote
        assert selection.trace_name == "OpenRouter: openai/gpt-5.4-mini"

    def test_local_selection_trace_name_is_the_model_name(self):
        selection = LlmSelection(backend="local", name="Qwen3.5-9B")
        assert not selection.is_remote
        assert selection.trace_name == "Qwen3.5-9B"


class TestRemoteChatModel:
    def test_posts_chat_completion_and_maps_usage(self, monkeypatch):
        calls: list[dict[str, Any]] = []

        def fake_post(url, json=None, headers=None, timeout=None):
            calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
            return FakeResponse(
                200,
                {
                    "choices": [{"message": {"content": '  {"briefing": "ok"}  '}}],
                    "usage": {
                        "prompt_tokens": 10,
                        "completion_tokens": 4,
                        "total_tokens": 14,
                    },
                },
            )

        monkeypatch.setattr("bikescout.app_llm.requests.post", fake_post)
        model = _remote_model().with_response_format(
            {"type": "json_object", "schema": {"type": "object"}}
        )
        result = model.invoke([SystemMessage(content="rules"), HumanMessage(content="a ride")])

        assert result.content == '{"briefing": "ok"}'
        assert result.usage_metadata == {
            "input_tokens": 10,
            "output_tokens": 4,
            "total_tokens": 14,
        }
        call = calls[0]
        assert call["url"] == "https://openrouter.ai/api/v1/chat/completions"
        assert call["json"]["model"] == "openai/gpt-5.4-mini"
        assert call["json"]["temperature"] == 0.0
        assert call["json"]["max_tokens"] == 1024
        assert call["json"]["response_format"] == {"type": "json_object"}
        assert call["json"]["messages"] == [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "a ride"},
        ]
        assert call["headers"]["Authorization"] == "Bearer sk-test-secret"
        assert call["timeout"] == 60.0

    def test_retries_without_response_format_when_rejected(self, monkeypatch):
        calls: list[dict[str, Any]] = []

        def fake_post(url, json=None, headers=None, timeout=None):
            calls.append(json or {})
            if len(calls) == 1:
                return FakeResponse(
                    400,
                    {"error": {"message": "response_format is not supported"}},
                )
            return FakeResponse(200, {"choices": [{"message": {"content": "{}"}}]})

        monkeypatch.setattr("bikescout.app_llm.requests.post", fake_post)
        result = (
            _remote_model()
            .with_response_format({"type": "json_object"})
            .invoke([HumanMessage(content="hi")])
        )

        assert result.content == "{}"
        assert calls[0]["response_format"] == {"type": "json_object"}
        assert "response_format" not in calls[1]

    def test_retries_with_max_completion_tokens(self, monkeypatch):
        calls: list[dict[str, Any]] = []

        def fake_post(url, json=None, headers=None, timeout=None):
            calls.append(json or {})
            if len(calls) == 1:
                return FakeResponse(
                    400,
                    {"error": {"message": "Unsupported parameter: 'max_tokens'"}},
                )
            return FakeResponse(200, {"choices": [{"message": {"content": "{}"}}]})

        monkeypatch.setattr("bikescout.app_llm.requests.post", fake_post)
        _remote_model().invoke([HumanMessage(content="hi")])

        assert calls[0]["max_tokens"] == 1024
        assert calls[1]["max_completion_tokens"] == 1024
        assert "max_tokens" not in calls[1]

    def test_reports_provider_error_without_leaking_the_key(self, monkeypatch):
        def fake_post(url, json=None, headers=None, timeout=None):
            return FakeResponse(
                401,
                {"error": {"message": "Invalid API key"}},
            )

        monkeypatch.setattr("bikescout.app_llm.requests.post", fake_post)
        with pytest.raises(RemoteLlmError) as excinfo:
            _remote_model().invoke([HumanMessage(content="hi")])

        message = str(excinfo.value)
        assert "OpenRouter request failed (401)" in message
        assert "Invalid API key" in message
        assert "sk-test-secret" not in message

    def test_wraps_network_errors(self, monkeypatch):
        def fake_post(url, json=None, headers=None, timeout=None):
            raise requests.ConnectionError("offline")

        monkeypatch.setattr("bikescout.app_llm.requests.post", fake_post)
        with pytest.raises(RemoteLlmError, match="Could not reach OpenRouter"):
            _remote_model().invoke([HumanMessage(content="hi")])

    def test_rejects_empty_choices(self, monkeypatch):
        def fake_post(url, json=None, headers=None, timeout=None):
            return FakeResponse(200, {"choices": []})

        monkeypatch.setattr("bikescout.app_llm.requests.post", fake_post)
        with pytest.raises(RemoteLlmError, match="returned no choices"):
            _remote_model().invoke([HumanMessage(content="hi")])


class TestFilterFreeModels:
    def test_keeps_free_variants_and_the_free_router(self):
        models = [
            "openai/gpt-5.4-mini",
            "deepseek/deepseek-r1:free",
            OPENROUTER_FREE_ROUTER,
            "google/gemma-4-31b-it:free",
        ]
        assert filter_free_models(models) == [
            "deepseek/deepseek-r1:free",
            OPENROUTER_FREE_ROUTER,
            "google/gemma-4-31b-it:free",
        ]

    def test_ignores_paid_models_only(self):
        assert filter_free_models(["openai/gpt-5.4-mini", "anthropic/claude-opus-4"]) == []


class TestFetchRemoteModels:
    def test_filters_non_chat_and_non_text_models(self, monkeypatch):
        def fake_get(url, headers=None, timeout=None):
            return FakeResponse(
                200,
                {
                    "data": [
                        {
                            "id": "openai/gpt-5.4-mini",
                            "architecture": {"output_modalities": ["text"]},
                        },
                        {
                            "id": "google/nano-banana-3",
                            "architecture": {"output_modalities": ["image"]},
                        },
                        {
                            "id": "text-embedding-3-small",
                            "architecture": {"output_modalities": ["text"]},
                        },
                        {"id": "openai/gpt-6.2-sol:batch"},
                    ]
                },
            )

        monkeypatch.setattr("bikescout.app_llm.requests.get", fake_get)
        assert fetch_remote_models("openrouter") == ["openai/gpt-5.4-mini"]

    def test_filters_opencode_models_by_type(self, monkeypatch):
        def fake_get(url, headers=None, timeout=None):
            return FakeResponse(
                200,
                {
                    "data": [
                        {"id": "gpt-5.4-mini", "type": "chat"},
                        {"id": "text-embedding-3-small", "type": "embedding"},
                        {"id": "kimi-k3", "type": "chat"},
                    ]
                },
            )

        monkeypatch.setattr("bikescout.app_llm.requests.get", fake_get)
        assert fetch_remote_models("opencode") == ["gpt-5.4-mini", "kimi-k3"]

    def test_custom_provider_has_no_model_endpoint(self, monkeypatch):
        def fake_get(*args, **kwargs):
            raise AssertionError("no request expected")

        monkeypatch.setattr("bikescout.app_llm.requests.get", fake_get)
        assert fetch_remote_models("custom") == []

    def test_reports_model_list_failures(self, monkeypatch):
        def fake_get(url, headers=None, timeout=None):
            return FakeResponse(500, {"error": {"message": "upstream down"}})

        monkeypatch.setattr("bikescout.app_llm.requests.get", fake_get)
        with pytest.raises(RemoteLlmError, match="OpenRouter model list failed"):
            fetch_remote_models("openrouter")


class TestLoadRemoteLlm:
    def test_builds_model_from_complete_selection(self):
        selection = LlmSelection(
            backend="remote",
            name="openai/gpt-5.4-mini",
            provider="openrouter",
            model_id="openai/gpt-5.4-mini",
            api_key="sk-test",
            base_url="https://openrouter.ai/api/v1",
        )
        model = load_remote_llm(selection)
        assert model is not None
        assert model.model_id == "openai/gpt-5.4-mini"
        assert model.extra_headers["X-Title"] == "BikeScout"

    def test_requires_key_model_and_base_url(self):
        selection = LlmSelection(
            backend="remote",
            name="x",
            provider="openrouter",
            model_id="x",
            api_key="",
            base_url="https://openrouter.ai/api/v1",
        )
        assert load_remote_llm(selection) is None

    def test_ignores_local_selection(self):
        assert load_remote_llm(LlmSelection(backend="local", name="Qwen3.5-9B")) is None


class TestRemotePromptSchema:
    def test_remote_prompt_embeds_json_schema(self, monkeypatch):
        captured: dict[str, Any] = {}

        def fake_post(url, json=None, headers=None, timeout=None):
            captured["payload"] = json
            return FakeResponse(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "content": '{"briefing": "ok", "tool": null, "can_execute": false}'
                            }
                        }
                    ]
                },
            )

        monkeypatch.setattr("bikescout.app_llm.requests.post", fake_post)
        result = generate_tactical_response(
            [{"role": "user", "content": "a ride"}], _remote_model()
        )

        assert json.loads(result)["briefing"] == "ok"
        system_prompt = captured["payload"]["messages"][0]["content"]
        assert "Return exactly one JSON object that matches this JSON schema:" in system_prompt
        assert '"required": ["briefing", "tool", "can_execute"]' in system_prompt
        assert captured["payload"]["response_format"] == {"type": "json_object"}

    def test_local_prompt_does_not_embed_schema(self):
        llm = StubLlama("{}")
        generate_tactical_response([{"role": "user", "content": "a ride"}], _model(llm))
        system_prompt = llm.calls[0]["messages"][0]["content"]
        assert "Return exactly one JSON object that matches this JSON schema:" not in system_prompt
