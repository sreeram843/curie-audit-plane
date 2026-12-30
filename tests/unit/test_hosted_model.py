import json

import httpx
import pytest

from curie_audit_plane import cli
from curie_audit_plane.adapters import factory
from curie_audit_plane.adapters.completion import CompletionRequest
from curie_audit_plane.adapters.openai_compatible import (
    complete_openai_compatible,
    validate_llm_endpoint,
)
from curie_audit_plane.config import Settings

DEEPSEEK = "https://api.deepseek.com"
ANSWER = {
    "findings": [{"text": "Creatinine is 1.4 mg/dL.", "evidence_refs": ["em-creat"]}],
    "summary": "It is 1.4 mg/dL.",
    "evidence_references": ["em-creat"],
    "uncertainty": "One day of results.",
    "assumptions": [],
    "missing_data": [],
    "follow_up_questions": [],
}


def _request(prompt="chart-question.v3"):
    return CompletionRequest(
        context_digest="d",
        context={"question": "Creatinine?", "records": [{"id": "em-creat", "type": "Observation", "text": "1.4"}]},
        evidence_ids=["em-creat"],
        prompt_version=prompt,
        model_id="m",
    )


def _complete(seen, prompt="chart-question.v3", **options):
    def handler(request):
        seen.append(request)
        message = {"content": json.dumps(ANSWER), "reasoning_content": "private thoughts"}
        return httpx.Response(200, json={"model": "deepseek-flash", "choices": [{"message": message}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return complete_openai_compatible(
            _request(prompt), base_url=DEEPSEEK, model="deepseek-flash", api_key="test-key", client=client, **options
        )


def test_a_hosted_model_is_refused_unless_the_caller_allows_it():
    with pytest.raises(ValueError, match="not approved"):
        validate_llm_endpoint(DEEPSEEK)
    with pytest.raises(ValueError, match="not approved"):
        _complete([])
    assert validate_llm_endpoint(DEEPSEEK, allow_hosted=True) == DEEPSEEK


@pytest.mark.parametrize(
    "url", ["http://api.deepseek.com", "https://api.deepseek.com:8443", "https://api.deepseek.com.example.org"]
)
def test_only_the_real_hosted_address_over_https_is_allowed(url):
    with pytest.raises(ValueError, match="not approved"):
        validate_llm_endpoint(url, allow_hosted=True)


def test_deepseek_gets_the_format_in_the_prompt_and_no_thinking():
    seen = []
    result = _complete(seen, allow_hosted=True)
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == f"{DEEPSEEK}/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer test-key"
    assert body["response_format"] == {"type": "json_object"} and body["thinking"] == {"type": "disabled"}
    assert "seed" not in body
    system = body["messages"][0]["content"]
    assert "JSON" in system and '"evidence_refs"' in system and "em-creat" in system
    manifest = result.manifest.model_dump_json()
    assert result.manifest.provider_id == "deepseek" and result.manifest.seed is None
    assert result.manifest.decoding_params["response_format"] == "json_object"
    assert "test-key" not in manifest and "private thoughts" not in manifest + result.output.model_dump_json()


@pytest.mark.parametrize("prompt", ["encounter-question.v1", "clinical-summary.v1"])
def test_only_chart_chat_prompts_may_leave_this_computer(prompt):
    seen = []
    with pytest.raises(ValueError, match="chart chat"):
        _complete(seen, prompt, allow_hosted=True)
    assert seen == []


def _settings(**values):
    return Settings(_env_file=None, llm_provider="openai_compatible", llm_model="local", **values)


def test_the_chat_can_use_its_own_model_and_nothing_else_changes():
    cfg = _settings(chat_llm_base_url=DEEPSEEK, chat_llm_model="deepseek-flash", chat_llm_api_key="k")
    chat = cfg.for_chat()
    assert (chat.llm_base_url, chat.llm_model, chat.llm_api_key) == (DEEPSEEK, "deepseek-flash", "k")
    assert cfg.llm_model == "local" and "127.0.0.1" in cfg.llm_base_url
    assert factory.hosted_service(chat) == "DeepSeek" and factory.hosted_service(cfg) is None
    assert _settings().for_chat().llm_model == "local"


def test_a_hosted_chat_model_is_unavailable_without_a_key(monkeypatch):
    calls = []

    def get(url, **options):
        calls.append((url, options))
        return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(factory.httpx, "get", get)
    cfg = _settings(chat_llm_base_url=DEEPSEEK, chat_llm_model="deepseek-flash")
    assert factory.model_available(cfg.for_chat(), allow_hosted=True) is False and calls == []
    cfg = cfg.model_copy(update={"chat_llm_api_key": "k"})
    assert factory.model_available(cfg.for_chat(), allow_hosted=True) is True
    assert calls[0][0] == f"{DEEPSEEK}/models" and calls[0][1]["headers"] == {"Authorization": "Bearer k"}


def test_the_chat_offers_deepseek_and_the_local_model():
    cfg = _settings(chat_llm_base_url=DEEPSEEK, chat_llm_model="deepseek-flash", chat_llm_api_key="k")
    assert [(m.id, m.name, m.outside_service) for m in cli.chat_models(None, cfg)] == [
        ("hosted", "DeepSeek", "DeepSeek"), ("local", "Local Mac mini", None),
    ]
    named = cfg.model_copy(update={"llm_label": "MedGemma"})
    assert cli.chat_models(None, named)[1].name == "MedGemma"


def test_the_chat_offers_one_model_when_only_one_is_set_up():
    assert [m.id for m in cli.chat_models(None, _settings())] == ["local"]
    stub = Settings(_env_file=None, chat_llm_base_url=DEEPSEEK, chat_llm_model="deepseek-flash", chat_llm_api_key="k")
    assert [m.id for m in cli.chat_models(None, stub)] == ["hosted"]


def test_the_local_choice_can_never_reach_an_outside_address(monkeypatch):
    monkeypatch.setattr(factory.httpx, "get", lambda *a, **k: pytest.fail("called an outside service"))
    cfg = _settings(
        llm_base_url=DEEPSEEK, llm_api_key="k",
        chat_llm_base_url=DEEPSEEK, chat_llm_model="deepseek-flash", chat_llm_api_key="k",
    )
    local = cli.chat_models(None, cfg)[-1]
    assert local.id == "local"
    with pytest.raises(ValueError):
        local.available()
