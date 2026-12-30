from dataclasses import replace
from urllib.parse import urlparse

import httpx

from curie_audit_plane.adapters.completion import (
    Completer,
    CompletionRequest,
    CompletionResult,
    complete_stub,
)
from curie_audit_plane.adapters.model_details import add_weights, read_model_details
from curie_audit_plane.adapters.openai_compatible import (
    HOSTED_LLM_SERVICES,
    complete_openai_compatible,
    normalize_base_url,
    resolve_chat_model,
    validate_llm_endpoint,
)
from curie_audit_plane.config import Settings, settings


def hosted_service(cfg: Settings) -> str | None:
    """Name of the outside service these settings send text to, if any."""
    return HOSTED_LLM_SERVICES.get(urlparse(cfg.llm_base_url).hostname or "")


def model_available(cfg: Settings | None = None, *, allow_hosted: bool = False) -> bool:
    """Whether the configured model server answers and lists the model. The stub is not a model."""
    cfg = cfg or settings
    if cfg.llm_provider != "openai_compatible":
        return False
    endpoint = validate_llm_endpoint(normalize_base_url(cfg.llm_base_url), allow_hosted=allow_hosted)
    if hosted_service(cfg) and not cfg.llm_api_key:
        return False
    headers = {"Authorization": f"Bearer {cfg.llm_api_key}"} if cfg.llm_api_key else {}
    try:
        listing = httpx.get(f"{endpoint}/models", headers=headers, timeout=3)
        listing.raise_for_status()
        return cfg.llm_model in {item.get("id") for item in listing.json().get("data", [])}
    except (httpx.HTTPError, ValueError, AttributeError):
        return False


def _described(result: CompletionResult, cfg: Settings, endpoint: str) -> CompletionResult:
    """Add the provider's description. Read after the reply, so a local model is loaded by then."""
    try:
        with httpx.Client(timeout=3) as client:
            details = read_model_details(endpoint, result.manifest.model_id, client=client, api_key=cfg.llm_api_key)
    except (httpx.HTTPError, ValueError):
        return result
    if details and not hosted_service(cfg):
        details = add_weights(details, result.manifest.model_id, cfg.model_weights_path)
    return replace(result, manifest=result.manifest.model_copy(update={"details": details}))


def completer_from_settings(cfg: Settings | None = None, *, allow_hosted: bool = False) -> Completer:
    cfg = cfg or settings
    if cfg.llm_provider != "openai_compatible":
        return complete_stub

    def _complete(request: CompletionRequest):
        model = cfg.llm_model
        endpoint = validate_llm_endpoint(normalize_base_url(cfg.llm_base_url), allow_hosted=allow_hosted)
        if not model or model == "curie-stub-summary":
            with httpx.Client(timeout=cfg.llm_timeout_seconds) as client:
                listing = client.get(f"{endpoint}/models")
                listing.raise_for_status()
                model = resolve_chat_model(listing.json(), preferred=cfg.llm_model)
        result = complete_openai_compatible(
            request,
            base_url=cfg.llm_base_url,
            model=model,
            api_key=cfg.llm_api_key,
            timeout_seconds=cfg.llm_timeout_seconds,
            allow_hosted=allow_hosted,
        )
        return _described(result, cfg, endpoint)

    return _complete
