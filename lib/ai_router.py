"""Small optional AI helpers for routing and hook gating."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from base64 import b64decode, b64encode
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

try:
    import anthropic
except ModuleNotFoundError:  # pragma: no cover - exercised through fallbacks
    anthropic = None

try:
    import openai
except ModuleNotFoundError:  # pragma: no cover - exercised through fallbacks
    openai = None

from models import (
    ROOT_DIR,
    candidates,
    generation_params,
    input_token_budget,
    load_config,
    model_family,
    model_record,
    parse_model_ref,
    resolve,
)

DEFAULT_MAX_TOKENS = 64000
DEFAULT_CLIENT_TIMEOUT_SECONDS = 30.0
DEFAULT_CLIENT_RETRIES = 2


def _flag_value(name: str, override: str | None = None) -> str:
    value = override
    if value is None:
        value = os.environ.get(name)
    if value is None:
        value = os.environ.get("AGENT_DO_AI")
    return (value or "auto").strip().lower()


def ai_requested(name: str, override: str | None = None) -> bool:
    """Return whether an optional AI path should attempt a model call."""
    value = _flag_value(name, override)
    if value in {"0", "false", "no", "off", "never", "disabled"}:
        return False
    available = (
        (anthropic is not None and bool(os.environ.get("ANTHROPIC_API_KEY")))
        or (openai is not None and bool(os.environ.get("OPENAI_API_KEY")))
        or bool(os.environ.get("OPENROUTER_API_KEY"))
        or bool(os.environ.get("GOOGLE_API_KEY"))
    )
    if value in {"1", "true", "yes", "on", "always"}:
        return available
    return available


def ai_model() -> str:
    return resolve("fast")["model"]


def ai_max_tokens() -> int:
    value = os.environ.get("AGENT_DO_AI_MAX_TOKENS")
    if value:
        try:
            parsed = int(value)
            if parsed > 0:
                return parsed
        except ValueError:
            pass
    return DEFAULT_MAX_TOKENS


def ai_effort() -> str:
    return os.environ.get("AGENT_DO_AI_EFFORT", "max")


def _message_text(response: Any) -> str:
    chunks = getattr(response, "content", None) or []
    texts: list[str] = []
    for chunk in chunks:
        if isinstance(chunk, dict):
            text = chunk.get("text")
        else:
            text = getattr(chunk, "text", None)
        if text:
            texts.append(str(text))
    return "\n".join(texts)


@dataclass
class LLMResponse:
    text: str
    provider: str
    model: str
    raw: Any
    family: str = ""


def _plain_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return str(content or "")
    texts: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        if item.get("type") in {"text", "input_text", "output_text"} and item.get(
            "text"
        ):
            texts.append(str(item["text"]))
    return "\n".join(texts)


_SUFFIX_MIMES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
}


def _image_payload(image: Any) -> tuple[str, str]:
    if isinstance(image, (bytes, bytearray)):
        return "image/png", b64encode(bytes(image)).decode("ascii")
    if isinstance(image, (str, Path)):
        path = Path(image)
        mime = _SUFFIX_MIMES.get(path.suffix.lower(), "image/png")
        return mime, b64encode(path.read_bytes()).decode("ascii")
    if not isinstance(image, dict):
        raise ValueError("images must be paths, bytes, or mappings")
    if image.get("path"):
        return _image_payload(image["path"])
    data = image.get("data") if image.get("data") is not None else image.get("base64")
    if not data:
        raise ValueError("image mapping requires path, data, or base64")
    mime = str(image.get("mime_type") or image.get("media_type") or "image/png")
    if isinstance(data, (bytes, bytearray)):
        return mime, b64encode(bytes(data)).decode("ascii")
    return mime, str(data)


def _cap_tokens(provider: str, model: str, requested: int) -> int:
    configured = model_record(load_config(), provider, model).get("max_tokens")
    if isinstance(configured, int) and configured > 0:
        return min(requested, configured)
    return requested


def _anthropic_call(
    role: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    json_schema: dict[str, Any] | None,
    images: list[Any],
    max_tokens: int,
    timeout_seconds: float,
    max_retries: int,
    effort: str | None = None,
) -> LLMResponse:
    if anthropic is None or not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY or Anthropic SDK is unavailable")
    system_parts = [
        _plain_content(item.get("content"))
        for item in messages
        if item.get("role") == "system"
    ]
    vendor_messages = [
        {
            "role": item.get("role", "user"),
            "content": _plain_content(item.get("content")),
        }
        for item in messages
        if item.get("role") in {"user", "assistant"}
    ]
    if images:
        blocks = [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": mime, "data": data},
            }
            for mime, data in (_image_payload(image) for image in images)
        ]
        if vendor_messages and vendor_messages[-1]["role"] == "user":
            text = _plain_content(vendor_messages[-1]["content"])
            vendor_messages[-1]["content"] = [*blocks, {"type": "text", "text": text}]
        else:
            vendor_messages.append({"role": "user", "content": blocks})
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": _cap_tokens("anthropic", model, max_tokens),
        "messages": vendor_messages,
    }
    kwargs.update(generation_params(model, "anthropic", role, effort_override=effort))
    if system_parts:
        kwargs["system"] = "\n\n".join(part for part in system_parts if part)
    if json_schema:
        output_config = kwargs.setdefault("output_config", {})
        output_config["format"] = {"type": "json_schema", "schema": json_schema}
    response = anthropic.Anthropic(
        timeout=timeout_seconds, max_retries=max_retries
    ).messages.create(**kwargs)
    return LLMResponse(_message_text(response), "anthropic", model, response)


def _openai_call(
    role: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    json_schema: dict[str, Any] | None,
    images: list[Any],
    max_tokens: int,
    timeout_seconds: float,
    max_retries: int,
    effort: str | None = None,
) -> LLMResponse:
    if openai is None or not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY or OpenAI SDK is unavailable")
    vendor_messages: list[dict[str, Any]] = []
    for item in messages:
        message_role = item.get("role", "user")
        if message_role == "system":
            message_role = "developer"
        vendor_messages.append(
            {"role": message_role, "content": _plain_content(item.get("content"))}
        )
    if images:
        blocks = [
            {"type": "input_image", "image_url": f"data:{mime};base64,{data}"}
            for mime, data in (_image_payload(image) for image in images)
        ]
        if vendor_messages and vendor_messages[-1]["role"] == "user":
            text = _plain_content(vendor_messages[-1]["content"])
            vendor_messages[-1]["content"] = [
                {"type": "input_text", "text": text},
                *blocks,
            ]
        else:
            vendor_messages.append({"role": "user", "content": blocks})
    kwargs: dict[str, Any] = {
        "model": model,
        "input": vendor_messages,
        "max_output_tokens": _cap_tokens("openai", model, max_tokens),
        "store": False,
    }
    kwargs.update(generation_params(model, "openai", role, effort_override=effort))
    if json_schema:
        kwargs["text"] = {
            "format": {
                "type": "json_schema",
                "name": "agent_do_response",
                "schema": json_schema,
                "strict": True,
            }
        }
    response = openai.OpenAI(
        timeout=timeout_seconds, max_retries=max_retries
    ).responses.create(**kwargs)
    return LLMResponse(str(response.output_text or ""), "openai", model, response)


def _http_json_post(
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    *,
    timeout_seconds: float,
    max_retries: int,
) -> dict[str, Any]:
    encoded = json.dumps(body).encode("utf-8")
    attempts = max(0, max_retries) + 1
    last_exc: Exception | None = None
    for attempt in range(attempts):
        req = Request(url, data=encoded, headers=headers, method="POST")
        try:
            with urlopen(req, timeout=timeout_seconds) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            try:
                raw_err = exc.read().decode("utf-8", errors="replace")
            except Exception:
                raw_err = ""
            if raw_err:
                setattr(exc, "_agent_do_error_body", raw_err)
            if exc.code in (400, 401, 403, 404) or attempt + 1 >= attempts:
                raise
            last_exc = exc
        except Exception as exc:
            if attempt + 1 >= attempts:
                raise
            last_exc = exc
    raise RuntimeError("HTTP request exhausted retries") from last_exc


def _openrouter_call(
    role: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    json_schema: dict[str, Any] | None,
    images: list[Any],
    max_tokens: int,
    timeout_seconds: float,
    max_retries: int,
    effort: str | None = None,
) -> LLMResponse:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY is unavailable")
    vendor_messages: list[dict[str, Any]] = [
        {
            "role": item.get("role", "user"),
            "content": _plain_content(item.get("content")),
        }
        for item in messages
    ]
    if images:
        blocks: list[dict[str, Any]] = [
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}
            for mime, data in (_image_payload(image) for image in images)
        ]
        if vendor_messages and vendor_messages[-1]["role"] == "user":
            text = _plain_content(vendor_messages[-1]["content"])
            vendor_messages[-1]["content"] = [{"type": "text", "text": text}, *blocks]
        else:
            vendor_messages.append({"role": "user", "content": blocks})
    body: dict[str, Any] = {
        "model": model,
        "messages": vendor_messages,
        "max_tokens": _cap_tokens("openrouter", model, max_tokens),
    }
    body.update(generation_params(model, "openrouter", role, effort_override=effort))
    if json_schema:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "agent_do_response",
                "strict": True,
                "schema": json_schema,
            },
        }
    response = _http_json_post(
        "https://openrouter.ai/api/v1/chat/completions",
        {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "agent-do/1.0",
        },
        body,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
    )
    choices = response.get("choices") or []
    message = (
        choices[0].get("message", {})
        if choices and isinstance(choices[0], dict)
        else {}
    )
    text = _plain_content(message.get("content"))
    return LLMResponse(text, "openrouter", model, response)


def _google_call(
    role: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    json_schema: dict[str, Any] | None,
    images: list[Any],
    max_tokens: int,
    timeout_seconds: float,
    max_retries: int,
    effort: str | None = None,
) -> LLMResponse:
    key = os.environ.get("GOOGLE_API_KEY")
    if not key:
        raise RuntimeError("GOOGLE_API_KEY is unavailable")
    system_parts = [
        _plain_content(item.get("content"))
        for item in messages
        if item.get("role") == "system"
    ]
    contents: list[dict[str, Any]] = []
    for item in messages:
        msg_role = item.get("role", "user")
        if msg_role == "system":
            continue
        contents.append(
            {
                "role": "model" if msg_role == "assistant" else "user",
                "parts": [{"text": _plain_content(item.get("content"))}],
            }
        )
    if images:
        img_parts = [
            {"inlineData": {"mimeType": mime, "data": data}}
            for mime, data in (_image_payload(image) for image in images)
        ]
        if contents and contents[-1]["role"] == "user":
            contents[-1]["parts"] = [*img_parts, *contents[-1]["parts"]]
        else:
            contents.append({"role": "user", "parts": img_parts})
    gen_config: dict[str, Any] = {
        "maxOutputTokens": _cap_tokens("google", model, max_tokens),
    }
    gen_config.update(generation_params(model, "google", role, effort_override=effort))
    if json_schema:
        gen_config["responseMimeType"] = "application/json"
        gen_config["responseJsonSchema"] = json_schema
    body: dict[str, Any] = {
        "contents": contents,
        "generationConfig": gen_config,
    }
    if system_parts:
        body["systemInstruction"] = {
            "parts": [{"text": "\n\n".join(part for part in system_parts if part)}]
        }
    response = _http_json_post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{quote(model, safe='')}:generateContent",
        {"x-goog-api-key": key, "Content-Type": "application/json"},
        body,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
    )
    candidates_list = response.get("candidates") or []
    parts = (
        candidates_list[0].get("content", {}).get("parts") or []
        if candidates_list and isinstance(candidates_list[0], dict)
        else []
    )
    texts = [
        str(part.get("text"))
        for part in parts
        if isinstance(part, dict) and part.get("text") and not part.get("thought")
    ]
    return LLMResponse("\n".join(texts), "google", model, response)


def _run_creds_reveal(secret_name: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(ROOT_DIR / "agent-do"), "creds", "get", secret_name, "--reveal"],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )


def _hydrate_google_api_key() -> str | None:
    env_key = (os.environ.get("GOOGLE_API_KEY") or "").strip()
    if env_key:
        return env_key
    agent_do_bin = ROOT_DIR / "agent-do"
    if not agent_do_bin.is_file():
        return None
    try:
        completed = _run_creds_reveal("GOOGLE_API_KEY")
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    revealed = (completed.stdout or "").strip()
    return revealed or None


def media_call(
    role: str = "media",
    *,
    prompt: str,
    image_config: dict[str, Any] | None = None,
    response_modalities: list[str] | None = None,
    images: list[Any] | None = None,
    thinking_level: str | None = None,
    timeout: int = 300,
    model: str | None = None,
) -> dict[str, Any]:
    """Call Google multimodal generation (`generateContent`) as a unary request and return text + binary inlineData parts."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("media_call requires a non-empty prompt")
    if timeout <= 0:
        raise ValueError("media_call timeout must be positive")

    config = load_config()
    if model and model.strip():
        raw_ref = model.strip()
        provider, model_name = (
            parse_model_ref(raw_ref) if "/" in raw_ref else ("google", raw_ref)
        )
        chain = [
            {
                "provider": provider,
                "model": model_name,
                "role": role,
                "capabilities": model_record(config, provider, model_name),
            }
        ]
    else:
        chain = candidates(role)

    google_chain = [item for item in chain if item.get("provider") == "google"]
    if not google_chain:
        raise RuntimeError(f"no Google media model configured for role '{role}'")

    key = _hydrate_google_api_key()
    if not key:
        raise RuntimeError(
            "GOOGLE_API_KEY is unavailable; export GOOGLE_API_KEY or run `agent-do creds store GOOGLE_API_KEY --stdin`"
        )

    user_parts: list[dict[str, Any]] = [
        {"inlineData": {"mimeType": mime, "data": b64_data}}
        for mime, b64_data in (_image_payload(image) for image in (images or []))
    ]
    user_parts.append({"text": prompt})

    modalities = [
        str(item).upper()
        for item in (response_modalities if response_modalities else ["TEXT", "IMAGE"])
    ]
    requested_task = (
        str(image_config.get("task") or "").strip().upper()
        if isinstance(image_config, dict) and image_config.get("task")
        else ""
    )
    task_capability_map = {
        "SVG_LAYERING": "svg_layering",
        "LAYER_DECOMPOSITION": "layer_decomposition",
    }
    required_capability = task_capability_map.get(requested_task)

    last_error: Exception | None = None
    failed: dict[str, Any] | None = None
    failed_models: list[str] = []
    unsupported_fallbacks: list[str] = []

    for selected in google_chain:
        caps = selected.get("capabilities")
        record = (
            caps
            if isinstance(caps, dict) and caps
            else model_record(config, "google", selected["model"])
        )
        model_caps = (record or {}).get("capabilities")
        if not isinstance(model_caps, dict):
            model_caps = {}

        if required_capability and isinstance(
            model_caps.get(required_capability), dict
        ):
            if model_caps[required_capability].get("supported") is False:
                unsupported_fallbacks.append(f"google/{selected['model']}")
                continue

        if failed is not None:
            _report_fallback(role, failed, selected)
            failed = None

        gen_config: dict[str, Any] = {
            "responseModalities": modalities,
        }
        if image_config:
            gen_config["imageConfig"] = dict(image_config)
        if thinking_level:
            thinking_cap = model_caps.get("thinking_level")
            if not (
                isinstance(thinking_cap, dict)
                and thinking_cap.get("supported") is False
            ):
                gen_config["thinkingConfig"] = {
                    "thinkingLevel": str(thinking_level).strip().upper()
                }

        body: dict[str, Any] = {
            "contents": [{"role": "user", "parts": user_parts}],
            "generationConfig": gen_config,
        }

        api_id = str((record or {}).get("api_id") or selected["model"]).strip()
        started = time.monotonic()
        try:
            response = _http_json_post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{quote(api_id, safe='')}:generateContent",
                {"x-goog-api-key": key, "Content-Type": "application/json"},
                body,
                timeout_seconds=float(timeout),
                max_retries=DEFAULT_CLIENT_RETRIES,
            )
        except Exception as exc:
            if _model_not_found(exc):
                last_error = exc
                failed = selected
                failed_models.append(f"google/{selected['model']}")
                continue
            if required_capability and _media_task_unsupported(exc, requested_task):
                last_error = exc
                failed = selected
                unsupported_fallbacks.append(f"google/{selected['model']}")
                continue
            raise

        elapsed_ms = max(0, round((time.monotonic() - started) * 1000))
        candidates_list = response.get("candidates") or []
        raw_parts = (
            candidates_list[0].get("content", {}).get("parts") or []
            if candidates_list and isinstance(candidates_list[0], dict)
            else []
        )
        texts: list[str] = []
        inline_data: list[dict[str, Any]] = []
        ordered_parts: list[dict[str, Any]] = []
        for part in raw_parts:
            if not isinstance(part, dict) or part.get("thought"):
                continue
            if part.get("text"):
                text_val = str(part["text"])
                texts.append(text_val)
                ordered_parts.append({"kind": "text", "text": text_val})
            inline = part.get("inlineData") or part.get("inline_data")
            if isinstance(inline, dict) and inline.get("data") is not None:
                mime_val = str(
                    inline.get("mimeType")
                    or inline.get("mime_type")
                    or "application/octet-stream"
                )
                decoded = b64decode(str(inline["data"]))
                entry = {"mime_type": mime_val, "data": decoded}
                inline_data.append(entry)
                ordered_parts.append({"kind": "inline_data", **entry})

        return {
            "provider": "google",
            "role": role,
            "model": api_id,
            "text": "\n".join(texts),
            "texts": texts,
            "inline_data": inline_data,
            "images": inline_data,
            "parts": ordered_parts,
            "usage": response.get("usageMetadata") or {},
            "elapsed_ms": elapsed_ms,
            "raw": response,
        }

    if required_capability and unsupported_fallbacks:
        tried_note = (
            f"primary model {', '.join(failed_models)} was unavailable (HTTP 404/400 model-not-found), and "
            if failed_models
            else ""
        )
        raise RuntimeError(
            f"media model chain exhausted for role '{role}' (task={requested_task}): "
            f"{tried_note}fallback model(s) {', '.join(unsupported_fallbacks)} do not support "
            f"{requested_task} ({required_capability}). Configure a GOOGLE_API_KEY with "
            f"google/gemini-nano-banana-3 access, set AGENT_DO_MODEL_MEDIA to an endpoint supporting "
            f"{required_capability}, or use standard raster image generation / local SVG assets."
        ) from last_error

    raise RuntimeError(f"media model chain exhausted for role '{role}'") from last_error


def _exception_status(exc: Exception) -> int | None:
    code = getattr(
        exc, "status_code", getattr(exc, "status", getattr(exc, "code", None))
    )
    return code if isinstance(code, int) else None


def _exception_detail(exc: Exception) -> str:
    parts = [
        str(exc),
        str(getattr(exc, "_agent_do_error_body", "") or ""),
        str(getattr(exc, "body", "") or ""),
        str(getattr(exc, "message", "") or ""),
    ]
    return " ".join(part for part in parts if part).lower()


def _model_not_found(exc: Exception) -> bool:
    status = _exception_status(exc)
    if status == 404:
        return True
    if status == 400:
        detail = _exception_detail(exc)
        not_found_markers = (
            "model_not_found",
            "model not found",
            "is not found",
            "does not exist",
            "not a valid model",
            "unknown model",
            "invalid model",
            "unrecognized model",
            "not supported for generatecontent",
            "models/",
        )
        if any(marker in detail for marker in not_found_markers):
            # Do not misclassify imageConfig/task schema errors as model-not-found.
            if "image_config" in detail or "imageconfig" in detail:
                return False
            return True
    return False


def _media_task_unsupported(exc: Exception, requested_task: str) -> bool:
    if _exception_status(exc) != 400:
        return False
    detail = _exception_detail(exc)
    task_lower = requested_task.lower()
    return any(
        marker in detail
        for marker in (
            task_lower,
            'unknown name "task"',
            "unknown name 'task'",
            "image_config",
            "imageconfig",
            "svg_layering",
            "layer_decomposition",
        )
    )


def _report_fallback(
    role: str, failed: dict[str, Any], selected: dict[str, Any]
) -> None:
    print(
        f"agent-do models: {failed['provider']}/{failed['model']} was not found; "
        f"falling back to {selected['provider']}/{selected['model']}",
        file=sys.stderr,
    )
    try:
        from telemetry import append_event

        append_event(
            "model_fallback",
            "models",
            role=role,
            failed_provider=failed["provider"],
            failed_model=failed["model"],
            selected_provider=selected["provider"],
            selected_model=selected["model"],
        )
    except Exception:
        pass


def role_timeout_seconds(role: str) -> float:
    """Return `roles.<role>.timeout` from models.yaml, else the client default.

    Slow roles (vision critiques over screenshots, code edits over whole
    source files) declare a longer per-request timeout; a missing, malformed,
    or non-positive value falls back to DEFAULT_CLIENT_TIMEOUT_SECONDS.
    """
    try:
        roles = load_config().get("roles") or {}
    except Exception:
        return DEFAULT_CLIENT_TIMEOUT_SECONDS
    role_config = roles.get(role) if isinstance(roles, dict) else None
    if not isinstance(role_config, dict):
        return DEFAULT_CLIENT_TIMEOUT_SECONDS
    value = role_config.get("timeout")
    if isinstance(value, bool):
        return DEFAULT_CLIENT_TIMEOUT_SECONDS
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return DEFAULT_CLIENT_TIMEOUT_SECONDS
    return seconds if seconds > 0 else DEFAULT_CLIENT_TIMEOUT_SECONDS


def llm_call(
    role: str,
    messages: list[dict[str, Any]],
    *,
    json_schema: dict[str, Any] | None = None,
    images: list[Any] | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    timeout_seconds: float | None = None,
    max_retries: int = DEFAULT_CLIENT_RETRIES,
    effort: str | None = None,
    model_override: str | None = None,
    exclude_families: Collection[str] | None = None,
    strict_family_exclusion: bool = False,
    input_tokens: int | None = None,
) -> LLMResponse:
    """Call an internal role, crossing providers only on model-not-found.

    `timeout_seconds=None` resolves the role's `timeout` from models.yaml
    (falling back to DEFAULT_CLIENT_TIMEOUT_SECONDS); an explicit number wins.
    `model_override` optionally prepends one `provider/model` ref ahead of the
    configured role chain while preserving the role's fallback chain and policy.
    `exclude_families` prefers rival labs, or forbids same-lab calls when strict.
    `input_tokens` is an optional caller-supplied conservative token count of
    the complete request (including schema/media). When supplied, admit each
    credential-ready candidate against its own models.yaml input budget.
    Oversized requests fail before transport, including after a 404 fallback.
    """
    if timeout_seconds is None:
        timeout_seconds = role_timeout_seconds(role)
    if input_tokens is not None and (
        isinstance(input_tokens, bool)
        or not isinstance(input_tokens, int)
        or input_tokens < 0
    ):
        raise ValueError("input_tokens must be a nonnegative integer")
    chain = [
        selected
        for selected in candidates(
            role,
            model_override=model_override,
            exclude_families=exclude_families,
            strict_family_exclusion=strict_family_exclusion,
        )
        if (
            selected["provider"] == "anthropic"
            and anthropic is not None
            and os.environ.get("ANTHROPIC_API_KEY")
        )
        or (
            selected["provider"] == "openai"
            and openai is not None
            and os.environ.get("OPENAI_API_KEY")
        )
        or (
            selected["provider"] == "openrouter"
            and os.environ.get("OPENROUTER_API_KEY")
        )
        or (selected["provider"] == "google" and os.environ.get("GOOGLE_API_KEY"))
    ]
    if not chain:
        if strict_family_exclusion:
            excluded = sorted(
                {
                    str(f).strip().lower()
                    for f in (exclude_families or ())
                    if str(f).strip()
                }
            )
            raise RuntimeError(
                f"no rival-lab candidate with configured credentials and SDK can serve "
                f"model role '{role}'; excluded families: {', '.join(excluded) or '(none)'}"
            )
        raise RuntimeError(
            f"no configured provider credential and SDK can serve model role '{role}'"
        )
    last_error: Exception | None = None
    failed: dict[str, Any] | None = None
    for selected in chain:
        if input_tokens is not None:
            budget = input_token_budget(selected["provider"], selected["model"])
            if input_tokens > budget:
                raise ValueError(
                    f"{role}: complete input requires {input_tokens} tokens; "
                    f"{selected['provider']}/{selected['model']} budget is {budget}"
                )
        if failed is not None:
            _report_fallback(role, failed, selected)
            failed = None
        try:
            call = {
                "anthropic": _anthropic_call,
                "openai": _openai_call,
                "openrouter": _openrouter_call,
                "google": _google_call,
            }[selected["provider"]]
            response = call(
                role,
                selected["model"],
                messages,
                json_schema=json_schema,
                images=images or [],
                max_tokens=max_tokens,
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
                effort=effort,
            )
            response.family = selected.get("family") or model_family(
                selected["provider"], selected["model"]
            )
            return response
        except Exception as exc:
            if not _model_not_found(exc):
                raise
            last_error = exc
            failed = selected
    raise RuntimeError(f"model chain exhausted for role '{role}'") from last_error


def _extract_json(text: str) -> dict | None:
    stripped = text.strip()
    if "```json" in stripped:
        stripped = stripped.split("```json", 1)[1].split("```", 1)[0].strip()
    elif stripped.startswith("```") and "```" in stripped[3:]:
        stripped = stripped.split("```", 1)[1].split("```", 1)[0].strip()

    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            payload = json.loads(stripped[start : end + 1])
        except json.JSONDecodeError:
            return None

    return payload if isinstance(payload, dict) else None


def call_json_model(
    prompt: str,
    *,
    flag_name: str,
    flag_override: str | None = None,
    max_tokens: int | None = None,
    system: str | None = None,
    timeout_seconds: float | None = DEFAULT_CLIENT_TIMEOUT_SECONDS,
    max_retries: int = DEFAULT_CLIENT_RETRIES,
) -> dict | None:
    """Call the configured fast model and parse a JSON object, returning None on fallback-worthy failure."""
    if not ai_requested(flag_name, flag_override):
        return None

    messages: list[dict[str, Any]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    try:
        response = llm_call(
            "fast",
            messages,
            max_tokens=max_tokens or ai_max_tokens(),
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        )
    except Exception:
        return None

    payload = _extract_json(response.text)
    if payload is not None:
        payload.setdefault("_model", response.model)
        payload.setdefault("_provider", response.provider)
    return payload
