import json

import httpx
import pytest

from curie_audit_plane.adapters import factory
from curie_audit_plane.adapters.completion import CompletionRequest
from curie_audit_plane.adapters.model_details import read_model_details
from curie_audit_plane.adapters.openai_compatible import complete_openai_compatible
from curie_audit_plane.config import Settings

DEEPSEEK = "https://api.deepseek.com"
LOCAL = "http://127.0.0.1:1234/v1"
HOSTED = {
    "id": "deepseek-flash", "owned_by": "deepseek", "name": "DeepSeek-V4.1-Flash", "context_window": 1048576,
    "max_output_tokens": 393216, "input_modalities": ["text", "image"], "output_modalities": ["text"],
    "client_metadata": {"badge": "x"},
}
STUDIO = {
    "key": "medgemma", "display_name": "Medgemma 1.5 4B Instruct", "publisher": "curie", "architecture": "gemma3",
    "quantization": {"name": "4bit", "bits_per_weight": 4}, "size_bytes": 3434081878, "params_string": "4B",
    "format": "mlx", "max_context_length": 131072,
    "loaded_instances": [{"id": "medgemma", "config": {"context_length": 8192}}],
}
ANSWER = {
    "findings": [], "summary": "Not on this chart.", "evidence_references": [], "uncertainty": "u",
    "assumptions": [], "missing_data": [], "follow_up_questions": [],
}


def _client(replies, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        reply = replies.get(request.url.path)
        return httpx.Response(200, json=reply) if reply is not None else httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_deepseek_details_are_kept_and_weights_are_said_to_be_missing():
    seen = []
    with _client({"/models": {"data": [HOSTED]}}, seen) as client:
        details = read_model_details(DEEPSEEK, "deepseek-flash", client=client, api_key="secret-key")
    assert details["name"] == "DeepSeek-V4.1-Flash" and details["publisher"] == "deepseek"
    assert details["context_window"] == 1048576 and details["max_output_tokens"] == 393216
    assert details["input_modalities"] == ["text", "image"] and details["read_at"]
    assert {"weights_sha256", "parameters", "quantization", "architecture"} <= set(details["not_provided"])
    assert seen[0].headers["authorization"] == "Bearer secret-key"
    assert "secret-key" not in json.dumps(details) and "client_metadata" not in details


def test_lm_studio_describes_the_weights_file():
    with _client({"/api/v1/models": {"models": [STUDIO]}}) as client:
        details = read_model_details(LOCAL, "medgemma", client=client)
    assert details["architecture"] == "gemma3" and details["parameters"] == "4B" and details["format"] == "mlx"
    assert details["quantization"] == "4bit" and details["bits_per_weight"] == 4
    assert details["size_bytes"] == 3434081878
    assert details["context_window"] == 131072 and details["loaded_context"] == 8192
    assert "weights_sha256" in details["not_provided"] and "parameters" not in details["not_provided"]


@pytest.mark.parametrize("loaded", [5, None, ["x", None]])
def test_odd_loaded_copies_do_not_break_the_description(loaded):
    with _client({"/api/v1/models": {"models": [{**STUDIO, "loaded_instances": loaded}]}}) as client:
        details = read_model_details(LOCAL, "medgemma", client=client)
    assert details["architecture"] == "gemma3" and "loaded_context" not in details


def test_another_local_server_still_gives_what_the_plain_list_has():
    with _client({"/v1/models": {"data": [{"id": "medgemma", "owned_by": "me"}]}}) as client:
        details = read_model_details(LOCAL, "medgemma", client=client)
    assert details["publisher"] == "me" and "architecture" in details["not_provided"]


@pytest.mark.parametrize("reply", [{}, {"data": "no"}, {"data": [None, {"id": "other"}]}, []])
def test_no_usable_description_gives_none(reply):
    with _client({"/models": reply}) as client:
        assert read_model_details(DEEPSEEK, "deepseek-flash", client=client) is None


def test_odd_values_are_dropped():
    odd = {"id": "deepseek-flash", "name": "x" * 500, "owned_by": {"a": 1}, "context_window": True, "max_output_tokens": -4,
           "input_modalities": ["text", 5, "y" * 500]}
    with _client({"/models": {"data": [odd]}}) as client:
        details = read_model_details(DEEPSEEK, "deepseek-flash", client=client)
    assert not {"name", "publisher", "context_window", "max_output_tokens"} & set(details)
    assert details["input_modalities"] == ["text"]


def _request():
    return CompletionRequest(
        context_digest="d", context={"question": "Lactate?", "records": []}, evidence_ids=[], prompt_version="chart-question.v3"
    )


REPLY = {
    "id": "reply-1", "created": 1798599658, "model": "deepseek-flash", "system_fingerprint": "73542ed2",
    "choices": [{"message": {"content": json.dumps(ANSWER)}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
              "prompt_tokens_details": {"cached_tokens": 8}, "completion_tokens_details": {"reasoning_tokens": 0}},
}


def _complete(reply):
    with _client({"/chat/completions": reply}) as client:
        return complete_openai_compatible(
            _request(), base_url=DEEPSEEK, model="deepseek-flash", api_key="k", client=client, allow_hosted=True
        )


def test_what_the_reply_says_about_itself_is_kept():
    result = _complete(REPLY)
    assert result.manifest.reply == {
        "id": "reply-1", "system_fingerprint": "73542ed2", "finish_reason": "stop", "created_at": "2026-12-30T03:00:58+00:00",
    }
    assert result.manifest.requested_model == "deepseek-flash"
    assert result.token_usage["cached_tokens"] == 8 and result.token_usage["reasoning_tokens"] == 0
    assert result.manifest.decoding_params["thinking"] == "disabled"


def test_a_reply_with_odd_details_still_gives_an_answer():
    result = _complete({**REPLY, "id": 5, "created": "soon", "system_fingerprint": None, "usage": {"prompt_tokens_details": 3}})
    assert result.manifest.reply == {"finish_reason": "stop"} and "cached_tokens" not in result.token_usage


@pytest.mark.parametrize("works", [True, False])
def test_the_answer_survives_when_the_description_cannot_be_read(monkeypatch, works):
    def read(*args, **options):
        if not works:
            raise httpx.ConnectError("down")
        return {"name": "DeepSeek-V4.1-Flash"}

    result = _complete(REPLY)
    monkeypatch.setattr(factory, "complete_openai_compatible", lambda *args, **options: result)
    monkeypatch.setattr(factory, "read_model_details", read)
    cfg = Settings(_env_file=None, llm_provider="openai_compatible", llm_base_url=DEEPSEEK, llm_model="deepseek-flash", llm_api_key="k")
    answer = factory.completer_from_settings(cfg, allow_hosted=True)(_request())
    assert answer.output.summary == "Not on this chart."
    assert answer.manifest.details == ({"name": "DeepSeek-V4.1-Flash"} if works else None)
