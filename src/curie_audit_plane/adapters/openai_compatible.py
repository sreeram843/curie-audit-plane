from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import ValidationError

from curie_audit_plane.adapters.completion import CompletionRequest, CompletionResult
from curie_audit_plane.adapters.model_details import extra_token_counts, reply_details
from curie_audit_plane.integrity.canonical import canonicalize
from curie_audit_plane.integrity.hashing import sha256_hex
from curie_audit_plane.models.manifests import ModelManifest, StructuredRationale

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
APPROVED_LLM_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# Reachable only when the caller allows it, and only for the chart chat over invented patients.
HOSTED_LLM_SERVICES = {"api.deepseek.com": "DeepSeek"}
APPROVED_LLM_SCHEMES = frozenset({"http", "https"})


def sanitize_llm_endpoint(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.hostname or ""
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{netloc}{path}"


def validate_llm_endpoint(url: str, *, allow_hosted: bool = False) -> str:
    parsed = urlparse(url)
    if parsed.username or parsed.password:
        raise ValueError("LLM endpoint must not include userinfo")
    if parsed.query:
        raise ValueError("LLM endpoint must not include query")
    if parsed.fragment:
        raise ValueError("LLM endpoint must not include fragment")
    if parsed.scheme not in APPROVED_LLM_SCHEMES:
        raise ValueError("LLM endpoint scheme is not approved")
    host = parsed.hostname or ""
    hosted = allow_hosted and host in HOSTED_LLM_SERVICES and parsed.scheme == "https" and parsed.port is None
    if host not in APPROVED_LLM_HOSTS and not hosted:
        raise ValueError("LLM endpoint host is not approved")
    return sanitize_llm_endpoint(url)


def normalize_base_url(url: str) -> str:
    trimmed = url.rstrip("/")
    if trimmed.endswith("/v1") or urlparse(trimmed).hostname in HOSTED_LLM_SERVICES:
        return trimmed
    return f"{trimmed}/v1"


def resolve_chat_model(payload: Mapping[str, Any], preferred: str = "") -> str:
    ids = [
        str(item["id"])
        for item in payload.get("data", [])
        if isinstance(item, dict) and item.get("id")
    ]
    if preferred and preferred in ids:
        return preferred
    for model_id in ids:
        if "embed" in model_id.lower():
            continue
        return model_id
    if preferred:
        return preferred
    raise ValueError("no chat model available from OpenAI-compatible endpoint")


def parse_rationale_content(content: str) -> StructuredRationale:
    text = _FENCE_RE.sub("", content.strip()).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("model response was not valid JSON") from exc
    try:
        return StructuredRationale.model_validate(data)
    except ValidationError as exc:
        raise ValueError("model response did not match structured rationale schema") from exc


def _choice_message_content(choice: object) -> str:
    if not isinstance(choice, dict):
        raise ValueError("OpenAI-compatible endpoint returned an invalid choice")
    message = choice.get("message")
    if not isinstance(message, dict):
        raise ValueError("OpenAI-compatible endpoint returned no message")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("OpenAI-compatible endpoint returned no message content")
    return content


QUESTION_PROMPT = "encounter-question.v1"
QUESTION_MAX_TOKENS = 1500
_CHART_RULES = (
    "You help a clinician read one patient's chart. Use only the supplied records. "
    "Return ONLY a JSON object. {task} "
    "Every finding lists in evidence_refs the ids of the records that state it. Copy values and units "
    "exactly as written. Do not repeat a finding, and leave out records that do not bear on the task. "
    "Describe what the records show. Never recommend, start, stop or change a treatment or dose. "
    "uncertainty: what limits this answer. missing_data: what would help but is not in the records. "
    "If the records do not answer, say so in summary and return no findings. "
    "Do not include hidden reasoning."
)
# Recorded prompt versions do not change: old records replay with the text they used.
CHART_TASKS = {
    "chart-question.v3": (
        "summary: answer the question directly in one or two sentences. If the question assumes something the "
        "records do not show, say that first. If the records do not hold the answer, write one full "
        "sentence that names what was asked for and says it is not on this chart. "
        "findings: up to four facts that support the answer, most important first, one short sentence each. "
        "For what is abnormal, use only the 'out of range now' lines. For better or worse, or what changed, use "
        "the lines that say rose or fell."
    ),
    "chart-summary.v4": (
        "summary: one sentence naming the main problem. "
        "findings: exactly one, at most two sentences: why the patient is in hospital, and whether they are "
        "getting better or worse according to the notes and the lines that say rose or fell. Leave out "
        "medications and allergies."
    ),
    "handoff-note.v2": (
        "summary: one sentence naming the main problem. "
        "findings: exactly one, at most two sentences: why the patient is in hospital and what changed most "
        "recently in the notes and vital signs. Leave out medications, allergies and tasks."
    ),
    "chart-question.v1": (
        "summary: answer the question directly in one or two sentences. "
        "findings: up to four facts that support the answer, most important first, one short sentence each. "
        "For better or worse, or what changed, use the lines that say rose or fell, not the medications."
    ),
    "chart-summary.v1": (
        "summary: two sentences on why the patient is in hospital and how they are now. "
        "findings: up to five main points covering problems, abnormal results and current medications."
    ),
    "vitals-review.v1": (
        "summary: one or two sentences on the overall direction of the vital signs. "
        "findings: one short sentence for each vital sign, saying whether it rose or fell, from what to "
        "what, and whether the latest reading is high or low."
    ),
    "medication-check.v1": (
        "findings: up to three points. Each pairs one active medication with one abnormal lab result or "
        "changing vital sign that matters for that medication, for example a blood pressure medicine while "
        "blood pressure is falling, or a medicine cleared by the kidneys while creatinine is rising. Write "
        "'<medication> is active while <reading> rose or fell from <first value> to <latest value>', and cite "
        "both records. Use each medication once. "
        "summary: one sentence naming the medications in the findings."
    ),
    "handoff-note.v1": (
        "summary: one sentence naming the main problem. "
        "findings: exactly four, in this order. First, starting 'Situation: ', why the patient is here and "
        "what changed most recently. Second, starting 'Background: ', other problems, allergy and current "
        "medications. Third, starting 'Assessment: ', the abnormal vital signs and results with their latest "
        "values. Fourth, starting 'To do: ', only the tasks written in a note, or 'none recorded'."
    ),
}
_FINDING_LIMITS = {
    "chart-question.v3": (0, 4),
    "chart-summary.v4": (1, 1),
    "handoff-note.v2": (1, 1),
    "chart-question.v1": (0, 4),
    "chart-summary.v1": (1, 5),
    "vitals-review.v1": (1, 5),
    "medication-check.v1": (0, 3),
    "handoff-note.v1": (4, 4),
}
QUESTION_PROMPTS = frozenset({QUESTION_PROMPT, *CHART_TASKS})


def _response_schema(prompt_version: str, evidence_ids: list[str] | None = None) -> dict[str, Any]:
    schema = StructuredRationale.model_json_schema()
    if prompt_version in QUESTION_PROMPTS:
        # Bounded lists: a small model can otherwise repeat items until it times out.
        for name, limit in {
            "findings": 6,
            "evidence_references": 12,
            "assumptions": 3,
            "missing_data": 4,
            "follow_up_questions": 3,
        }.items():
            schema["properties"][name]["maxItems"] = limit
        schema["$defs"]["Finding"]["properties"]["evidence_refs"]["maxItems"] = 4
        schema["$defs"]["Finding"]["required"] = ["text", "evidence_refs"]
        schema["properties"]["uncertainty"]["minLength"] = 1
    if prompt_version in CHART_TASKS and evidence_ids:
        # The model can only write IDs it was given.
        allowed = {"type": "string", "enum": list(evidence_ids)}
        schema["$defs"]["Finding"]["properties"]["evidence_refs"]["items"] = allowed
        schema["$defs"]["Finding"]["properties"]["evidence_refs"]["minItems"] = 1
        schema["properties"]["evidence_references"]["items"] = allowed
        # Findings first, so the summary is written from them.
        fields = schema["properties"]
        schema["properties"] = {"findings": fields.pop("findings"), **fields}
        if prompt_version == "handoff-note.v1":
            schema["$defs"]["Finding"]["properties"]["evidence_refs"]["maxItems"] = 12
        low, high = _FINDING_LIMITS[prompt_version]
        schema["properties"]["findings"].update(minItems=low, maxItems=high)
    return schema


def _system_prompt(evidence_ids: list[str], prompt_version: str) -> str:
    if prompt_version in CHART_TASKS:
        return _CHART_RULES.format(task=CHART_TASKS[prompt_version])
    allowed = ", ".join(evidence_ids) if evidence_ids else "(none provided)"
    if prompt_version == QUESTION_PROMPT:
        return (
            "You help a clinician check a hospital record. Answer the question using only the supplied "
            "records, which are a selected part of one de-identified encounter. Return ONLY a JSON object. "
            "summary: answer the question directly in one to three sentences. "
            "findings: only facts that bear on the question, each with evidence_refs listing the ids of "
            "the records that state it. Copy values, units and dates exactly as written. When comparing "
            "two results, state the earlier date first. "
            "uncertainty: what limits this answer. missing_data: what would be needed but is absent. "
            "If the records do not answer the question, say so in summary and return no findings. "
            "Do not include hidden reasoning. Cite only ids that appear in the records."
        )
    return (
        f"You are a clinical documentation assistant for prompt {prompt_version}. "
        "Summarize the bounded synthetic FHIR context for a human clinician reviewer. "
        "Return ONLY a JSON object with keys: summary, findings, evidence_references, "
        "uncertainty, assumptions, missing_data, follow_up_questions. "
        "findings is an array of objects with keys text and evidence_refs. "
        "Do not include chain_of_thought, hidden reasoning, or any other keys. "
        "Cite only these evidence IDs: "
        f"{allowed}. Do not invent identifiers. This is synthetic data, not a diagnosis."
    )


def _question_content(context: object) -> str:
    """Records first and the question last: a small model loses a question placed above them."""
    if not isinstance(context, dict):
        raise ValueError("a question needs a context with a question and records")
    lines = [f"[{item['id']}] {item['type']}: {item['text']}" for item in context["records"]]
    facts = "\n".join(context.get("facts") or [])
    worked_out = f"\n\nWorked out from the records:\n{facts}" if facts else ""
    return "Records:\n" + "\n".join(lines) + worked_out + f"\n\nQuestion: {context['question']}"


def complete_openai_compatible(
    request: CompletionRequest,
    *,
    base_url: str,
    model: str,
    api_key: str = "",
    timeout_seconds: float = 120,
    client: httpx.Client | None = None,
    allow_hosted: bool = False,
) -> CompletionResult:
    endpoint = validate_llm_endpoint(normalize_base_url(base_url), allow_hosted=allow_hosted)
    service = HOSTED_LLM_SERVICES.get(urlparse(endpoint).hostname or "")
    if service and request.prompt_version not in CHART_TASKS:
        raise ValueError("a hosted model may answer only the chart chat")
    messages = [
        {"role": "system", "content": _system_prompt(request.evidence_ids, request.prompt_version)},
        {
            "role": "user",
            "content": _question_content(request.context)
            if request.prompt_version in QUESTION_PROMPTS
            else json.dumps(
                {
                    "context_digest": request.context_digest,
                    "allowed_evidence_ids": request.evidence_ids,
                    "bounded_context": request.context,
                },
                default=str,
            ),
        },
    ]
    params = request.decoding_params or {}
    if request.prompt_version in QUESTION_PROMPTS:
        params = {"max_tokens": QUESTION_MAX_TOKENS, **params}
    temperature = params.get("temperature", 0)
    recorded_format = params.get("response_format")
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "response_format": recorded_format
        if isinstance(recorded_format, dict)
        else {
            "type": "json_schema",
            "json_schema": {
                "name": "structured_rationale",
                "strict": True,
                "schema": _response_schema(request.prompt_version, request.evidence_ids),
            },
        },
    }
    if service:
        # DeepSeek has no schema mode, so the format goes in the prompt and the reply is validated here.
        schema = json.dumps(_response_schema(request.prompt_version, request.evidence_ids))
        messages[0]["content"] += f"\nReply with one JSON object that follows this JSON schema:\n{schema}"
        body["response_format"] = {"type": "json_object"}
        # It thinks by default. Hidden reasoning is never requested or kept.
        body["thinking"] = {"type": "disabled"}
    for key in ("seed", "top_p", "max_tokens", "top_k", "presence_penalty", "frequency_penalty", "stop"):
        if key in params and params[key] is not None:
            body[key] = params[key]
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    requested_at = datetime.now(UTC)
    owns_client = client is None
    http = client or httpx.Client(timeout=timeout_seconds)
    try:
        response = http.post(f"{endpoint}/chat/completions", json=body, headers=headers)
        response.raise_for_status()
        payload = response.json()
    finally:
        if owns_client:
            http.close()
    responded_at = datetime.now(UTC)
    choices = payload.get("choices") or []
    if not choices:
        raise ValueError("OpenAI-compatible endpoint returned no choices")
    content = _choice_message_content(choices[0])
    # Ignore provider reasoning_content; it is not part of the audit contract.
    output = parse_rationale_content(content)
    usage = payload.get("usage") or {}
    token_usage = {
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "completion_tokens": usage.get("completion_tokens", 0),
        "total_tokens": usage.get("total_tokens", 0),
        "model": payload.get("model") or model,
        **extra_token_counts(usage),
    }
    returned_model = str(payload.get("model") or model)
    manifest = ModelManifest(
        model_id=returned_model,
        provider_id=service.lower() if service else "lmstudio",
        endpoint=sanitize_llm_endpoint(endpoint),
        model_version=returned_model,
        prompt_version=request.prompt_version,
        decoding_params={
            "temperature": temperature,
            "response_format": params.get("response_format", "json_object" if service else "json_schema"),
            **{key: value for key, value in params.items() if key not in {"temperature", "response_format"}},
            **({"thinking": "disabled"} if service else {}),
        },
        tool_policy=request.tool_policy or "knowledge.lookup",
        runtime="openai-compatible",
        seed=None if service else 0,
        requested_at=requested_at,
        responded_at=responded_at,
        requested_model=model,
        reply=reply_details(payload, choices[0]) or None,
    )
    return CompletionResult(
        output=output,
        manifest=manifest,
        request_digest=sha256_hex(canonicalize(body)),
        response_digest=sha256_hex(canonicalize(output.model_dump(mode="json"))),
        token_usage=token_usage,
    )
