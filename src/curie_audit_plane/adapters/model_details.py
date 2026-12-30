"""What a provider says about a model. Its own claims, copied down; nothing here is checked."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter

_MAX_TEXT = 120
# Listed as not provided when missing, so a reader sees the gap. No provider sends a digest of the weights.
_EXPECTED = (
    "name",
    "publisher",
    "architecture",
    "parameters",
    "format",
    "quantization",
    "size_bytes",
    "context_window",
    "weights_sha256",
)


class WeightsFile(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class WeightsFingerprint(BaseModel):
    """Taken by Curie from the model files, unlike the rest of a description."""

    files_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    weights: list[WeightsFile] = Field(min_length=1, max_length=200)
    file_count: int = Field(ge=1)
    size_bytes: int = Field(ge=1)
    measured_at: AwareDatetime


SAVED_WEIGHTS = TypeAdapter(dict[str, WeightsFingerprint])


def text(value: object) -> str | None:
    return value if isinstance(value, str) and value.isprintable() and 0 < len(value) <= _MAX_TEXT else None


def count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def child(value: object, key: str) -> dict[str, Any]:
    found = value.get(key) if isinstance(value, Mapping) else None
    return found if isinstance(found, dict) else {}


def present(values: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None and value != []}


def _texts(value: object) -> list[str]:
    return [item for item in value[:10] if text(item)] if isinstance(value, list) else []


def _items(client: httpx.Client, url: str, key: str, headers: dict[str, str]) -> list[dict[str, Any]]:
    response = client.get(url, headers=headers, timeout=3)
    if response.status_code != 200:
        return []
    payload = response.json()
    items = payload.get(key) if isinstance(payload, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _loaded_copy(item: dict[str, Any], model: str) -> dict[str, Any]:
    """With several copies loaded, only the one that carries this name is known to have answered."""
    loaded = item.get("loaded_instances")
    copies = loaded if isinstance(loaded, list) else []
    return next((one for one in copies if isinstance(one, dict) and one.get("id") == model), {})


def _from_studio(item: dict[str, Any], model: str) -> dict[str, Any]:
    return {
        "name": text(item.get("display_name")),
        "publisher": text(item.get("publisher")),
        "architecture": text(item.get("architecture")),
        "parameters": text(item.get("params_string")),
        "format": text(item.get("format")),
        "quantization": text(child(item, "quantization").get("name")),
        "bits_per_weight": count(child(item, "quantization").get("bits_per_weight")),
        "size_bytes": count(item.get("size_bytes")),
        "context_window": count(item.get("max_context_length")),
        "loaded_context": count(child(_loaded_copy(item, model), "config").get("context_length")),
    }


def _from_list(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": text(item.get("name")),
        "publisher": text(item.get("owned_by")),
        "context_window": count(item.get("context_window")),
        "max_output_tokens": count(item.get("max_output_tokens")),
        "input_modalities": _texts(item.get("input_modalities")),
        "output_modalities": _texts(item.get("output_modalities")),
    }


def read_model_details(
    endpoint: str, model: str, *, client: httpx.Client, api_key: str = ""
) -> dict[str, Any] | None:
    """Read the description of one model from an endpoint that was already approved."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    found: dict[str, Any] = {}
    if endpoint.endswith("/v1"):
        root = f"{urlparse(endpoint).scheme}://{urlparse(endpoint).netloc}"
        for item in _items(client, f"{root}/api/v1/models", "models", headers):
            if item.get("key") == model or _loaded_copy(item, model):
                found = present(_from_studio(item, model))
                break
    if not found:
        listed = _items(client, f"{endpoint}/models", "data", headers)
        found = present(next((_from_list(item) for item in listed if item.get("id") == model), {}))
    if not found:
        return None
    return {
        **found,
        "not_provided": [name for name in _EXPECTED if name not in found],
        "read_at": datetime.now(UTC).isoformat(),
    }


def add_weights(details: dict[str, Any], model: str, path: Path) -> dict[str, Any]:
    """Add the saved fingerprint of a local model, if the server still reports files of the same total size.

    A swap for files of exactly the same size goes unseen until the fingerprint is taken again.
    """
    try:
        saved = SAVED_WEIGHTS.validate_json(path.read_bytes()).get(model)
    except (OSError, ValueError):
        return details
    if saved is None:
        return details
    if saved.size_bytes != details.get("size_bytes"):
        return {**details, "weights": {"out_of_date": True, "measured_at": saved.measured_at.isoformat()}}
    return {
        **details,
        "weights": saved.model_dump(mode="json") | {"measured_at": saved.measured_at.isoformat()},
        "not_provided": [name for name in details.get("not_provided", []) if name != "weights_sha256"],
    }


def reply_details(payload: Mapping[str, Any], choice: object) -> dict[str, Any]:
    """What the reply says about itself, apart from the answer."""
    created = count(payload.get("created"))
    return present(
        {
            "id": text(payload.get("id")),
            "system_fingerprint": text(payload.get("system_fingerprint")),
            "finish_reason": text(choice.get("finish_reason")) if isinstance(choice, Mapping) else None,
            "created_at": datetime.fromtimestamp(created, UTC).isoformat() if created and created < 10**11 else None,
        }
    )


def extra_token_counts(usage: object) -> dict[str, int]:
    return present(
        {
            "cached_tokens": count(child(usage, "prompt_tokens_details").get("cached_tokens")),
            # The number only. The reasoning itself is never kept.
            "reasoning_tokens": count(child(usage, "completion_tokens_details").get("reasoning_tokens")),
        }
    )
