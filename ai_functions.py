from __future__ import annotations

from collections import OrderedDict
import base64
from typing import Iterable, Literal
import hashlib
import json
import os
import tempfile
import threading
import time

import httpx
import regex
import tiktoken
from openai.types.chat import ChatCompletionMessageParam
from presidio_analyzer import AnalyzerEngine

from models import (
    GPT_REASONING_MODEL_IDS,
    OLDER_GPT_MODEL_IDS,
    XAI_API_KEY,
    ModelId,
    ReasoningConfig,
    models,
    normalize_model_id,
)
from sealed_inference import sealed_request_active
from secure_openai_client import (
    GOOGLE_BASE_URL,
    SecureHTTPXClient,
    create_secure_openai_client,
    provider_host,
    resolve_proxy_url_from_env,
)
from secure_anthropic_client import create_secure_anthropic_client
from utils import (
    _get_presidio_analyzer,
    data_url_to_base64,
    fetch_image_to_base64,
    image_media_type,
    open_image,
    decode_base64_to_bytes,
    pdf_bytes_to_page_images_jpeg_b64,
)
from utils import (
    system_prompt,
    dbg,
    multireplace,
    runtime_log,
    swap_dict_keys_values,
    CONTEXT_TOKEN_BUDGET,
)

_DEFAULT_CREATE_SECURE_OPENAI_CLIENT = create_secure_openai_client
_DEFAULT_CREATE_SECURE_ANTHROPIC_CLIENT = create_secure_anthropic_client
_CLIENT_POOL_LOCK = threading.Lock()
_OPENAI_CLIENT_POOL: dict[tuple[str, str], object] = {}
_ANTHROPIC_CLIENT_POOL: dict[str, object] = {}

_TIKTOKEN_LOCK = threading.Lock()
_TIKTOKEN_ENCODINGS: dict[str, object] = {}

_ALLOWED_TEXT_DELTA_EVENT_TYPES = frozenset(
    {"response.output_text.delta", "output_text.delta", "response.text.delta"}
)


def requires_verified_inference() -> bool:
    # Fail closed for unrecognized settings.
    return os.environ.get("PRYV_REQUIRE_VERIFIED_INFERENCE", "false") != "false"


def assert_inference_allowed() -> None:
    """Verified-only releases send content to providers only for sealed (client-verified) requests."""
    if requires_verified_inference() and not sealed_request_active():
        raise RuntimeError("Client-verified inference is unavailable.")


SANDBOX_ANSWER = "This is a sandbox answer. The sandbox does not ask a model."


def _on_sandbox_host() -> bool:
    """Purchases on the sandbox host are free (Stripe test cards), so they must not buy real model calls."""
    from pinata import active_pinata_storage_environment

    return active_pinata_storage_environment() == "sandbox"


def _reset_provider_clients_for_testing() -> None:
    with _CLIENT_POOL_LOCK:
        _OPENAI_CLIENT_POOL.clear()
        _ANTHROPIC_CLIENT_POOL.clear()


def _get_openai_client(*, api_key: str | None, base_url: str | None = None):
    # Bypass pool when tests monkeypatch create_secure_openai_client.
    if create_secure_openai_client is not _DEFAULT_CREATE_SECURE_OPENAI_CLIENT:
        return create_secure_openai_client(api_key=api_key, base_url=base_url)
    cache_key = (base_url or "", api_key or "")
    with _CLIENT_POOL_LOCK:
        client = _OPENAI_CLIENT_POOL.get(cache_key)
        if client is None:
            client = create_secure_openai_client(api_key=api_key, base_url=base_url)
            _OPENAI_CLIENT_POOL[cache_key] = client
        return client


def _get_anthropic_client(*, api_key: str | None):
    # Bypass pool when tests monkeypatch create_secure_anthropic_client.
    if create_secure_anthropic_client is not _DEFAULT_CREATE_SECURE_ANTHROPIC_CLIENT:
        return create_secure_anthropic_client(api_key=api_key)
    cache_key = api_key or ""
    with _CLIENT_POOL_LOCK:
        client = _ANTHROPIC_CLIENT_POOL.get(cache_key)
        if client is None:
            client = create_secure_anthropic_client(api_key=api_key)
            _ANTHROPIC_CLIENT_POOL[cache_key] = client
        return client


def _has_local_tiktoken_cache(encoding_name: str) -> bool:
    cache_dir = (
        os.environ.get("TIKTOKEN_CACHE_DIR")
        or os.environ.get("DATA_GYM_CACHE_DIR")
        or os.path.join(tempfile.gettempdir(), "data-gym-cache")
    )
    if not cache_dir:
        return False
    blob_url = f"https://openaipublic.blob.core.windows.net/encodings/{encoding_name}.tiktoken"
    cache_key = hashlib.sha1(blob_url.encode("utf-8"), usedforsecurity=False).hexdigest()
    return os.path.exists(os.path.join(cache_dir, cache_key))


def _get_tiktoken_encoding(model_id: str | None = None):
    cache_key = model_id or "o200k_base"
    with _TIKTOKEN_LOCK:
        cached = _TIKTOKEN_ENCODINGS.get(cache_key)
        if cached is not None:
            return cached
    # A strict release cannot reach the server of the tables, which has no post-quantum key exchange. Without
    # this, every count would open two connections that fail.
    offline_only = (
        bool(os.environ.get("PYTEST_CURRENT_TEST"))
        or os.environ.get("TIKTOKEN_OFFLINE") == "1"
        or os.environ.get("NITRO_TLS_PROFILE") == "strict"
    )
    enc = None
    if model_id and (not offline_only or _has_local_tiktoken_cache("o200k_base") or _has_local_tiktoken_cache("cl100k_base")):
        try:
            enc = tiktoken.encoding_for_model(model_id)
        except Exception:
            enc = None
    if enc is None:
        if not offline_only or _has_local_tiktoken_cache("o200k_base"):
            try:
                enc = tiktoken.get_encoding("o200k_base")
            except Exception:
                enc = None
        if enc is None and (not offline_only or _has_local_tiktoken_cache("cl100k_base")):
            try:
                enc = tiktoken.get_encoding("cl100k_base")
            except Exception:
                enc = None
    if enc is not None:
        with _TIKTOKEN_LOCK:
            _TIKTOKEN_ENCODINGS[cache_key] = enc
    return enc


def _anthropic_thinking_kwargs(reasoning: ReasoningConfig | None) -> dict[str, object]:
    if not reasoning:
        return {}
    effort = str(reasoning.get("effort") or "").lower()
    if not effort or effort == "none":
        return {}
    if effort not in ("low", "medium", "high", "xhigh", "max"):
        effort = "medium"
    return {
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": effort},
    }


def _anthropic_max_tokens(reasoning: ReasoningConfig | None) -> int:
    """Output limit of a streamed Claude answer. Claude also thinks without a setting, and its
    thinking counts: Anthropic advises a large limit from `high` on, 64,000 at `xhigh` and `max`."""
    effort = (reasoning or {}).get("effort")
    return 64_000 if effort in ("high", "xhigh", "max") else 16_384


def _gemini_thinking_config(model_id: str, reasoning: ReasoningConfig | None) -> dict[str, object] | None:
    if not reasoning:
        return None
    effort = str(reasoning.get("effort") or "").lower()
    if not effort or effort == "none":
        return None
    level_map = {
        "minimal": "MINIMAL",
        "low": "LOW",
        "medium": "MEDIUM",
        "high": "HIGH",
        "xhigh": "XHIGH",
        "max": "XHIGH",
    }
    level = level_map.get(effort)
    if not level:
        return None
    if level == "XHIGH" and "xhigh" not in models[normalize_model_id(model_id)]["reasoning_efforts"]:
        level = "HIGH"
    return {"thinkingLevel": level}


def _gemini_tools_payload(
    model_id: str,
    tools: list[dict] | None,
    urls: list[str] | None = None,
) -> list[dict]:
    """Build Gemini REST tools list for web_search and URL context."""
    tools_payload: list[dict] = []
    try:
        if tools and models[model_id].get("supports_web_search"):
            for t in tools:
                if (isinstance(t, dict) and t.get("type") == "web_search") or (
                    isinstance(t, str) and t == "web_search"
                ):
                    tools_payload.append({"google_search": {}})
                    break
    except Exception:
        pass
    try:
        if isinstance(urls, list) and urls:
            tools_payload.append({"urlContext": {}})
    except Exception:
        pass
    return tools_payload


ai_httpx = SecureHTTPXClient(
    timeout=30.0,
    verify=True,  # Always verify SSL certificates
    follow_redirects=False,  # Don't follow redirects automatically
    allowed_hosts={provider_host(GOOGLE_BASE_URL)},  # Gemini only
)


_OPENAI_STREAM_RETRYABLE_ERRORS = (
    httpx.RemoteProtocolError,
    httpx.ReadError,
    httpx.TimeoutException,
    httpx.ConnectError,
    httpx.WriteError,
)
_OPENAI_STREAM_MAX_ATTEMPTS = 2

# Attachment names often carry personal details (for example
# "Jane_Doe_tax_return.pdf"), so provider payloads never include them.
_ATTACHMENT_NAME_KEYS = frozenset({"file_name", "fileName", "filename"})
_INTERNAL_PART_KEYS = frozenset({"_pryv_image_redacted"}) | _ATTACHMENT_NAME_KEYS


def _strip_internal_keys_from_part(part):
    if not isinstance(part, dict):
        return part
    return {key: value for key, value in part.items() if key not in _INTERNAL_PART_KEYS}


def _without_attachment_names(parts):
    if not isinstance(parts, list):
        return parts
    return [
        {key: value for key, value in part.items() if key not in _ATTACHMENT_NAME_KEYS}
        if isinstance(part, dict)
        else part
        for part in parts
    ]


def _pdf_pages_for_xai(pdf_b64: str) -> list[str]:
    """xAI reads no PDFs. The redactor has already refused documents over PII_PDF_MAX_PAGES."""
    max_pages = int(os.environ.get("PII_PDF_MAX_PAGES", "20"))
    return pdf_bytes_to_page_images_jpeg_b64(decode_base64_to_bytes(pdf_b64), max_pages=max_pages, dpi=144)


def _provider_pdf_filename(index: int) -> str:
    return f"document-{index}.pdf"


def _truncate_log_value(value: object, *, limit: int = 256) -> str | None:
    try:
        text = str(value).strip()
    except Exception:
        return None
    if not text:
        return None
    if len(text) > limit:
        return text[:limit]
    return text


def _summarize_provider_error_body(body: object) -> dict | None:
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            preview: dict[str, object] = {}
            for key in ("type", "code", "param", "message"):
                value = error.get(key)
                truncated = _truncate_log_value(value)
                if truncated is not None:
                    preview[key] = truncated
            if preview:
                return preview
        try:
            return {"keys": sorted(str(key) for key in body.keys())[:10]}
        except Exception:
            return {"kind": "dict"}
    if isinstance(body, list):
        return {"kind": "list", "items": len(body)}
    truncated = _truncate_log_value(body)
    if truncated is not None:
        return {"message": truncated}
    return None


def _log_openai_responses_error(
    operation: str,
    *,
    model_id: ModelId,
    request_id: str | None,
    reasoning: ReasoningConfig | None,
    error: object,
) -> None:
    try:
        payload: dict[str, object] = {
            "provider": "openai",
            "operation": operation,
            "model_id": model_id,
            "error_type": type(error).__name__,
        }
        if isinstance(request_id, str) and request_id:
            payload["request_id"] = request_id
        if isinstance(reasoning, dict):
            effort = reasoning.get("effort")
            if isinstance(effort, str) and effort:
                payload["reasoning_effort"] = effort
        status_code = getattr(error, "status_code", None)
        if isinstance(status_code, int):
            payload["upstream_status"] = status_code
        upstream_request_id = getattr(error, "request_id", None)
        if isinstance(upstream_request_id, str) and upstream_request_id:
            payload["upstream_request_id"] = upstream_request_id
        body = getattr(error, "body", None)
        if body is None and isinstance(error, (dict, list, str)):
            body = error
        body_preview = _summarize_provider_error_body(body)
        if body_preview is not None:
            payload["upstream_error"] = body_preview
        runtime_log("openai.responses.error", payload, level="ERROR")
    except Exception:
        pass


def _usage_value(container: object, key: str) -> object:
    if isinstance(container, dict):
        return container.get(key)
    return getattr(container, key, None)


def _summarize_response_usage(usage: object) -> dict | None:
    if usage is None:
        return None

    summary: dict[str, object] = {}
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        value = _usage_value(usage, key)
        if isinstance(value, int):
            summary[key] = value

    output_details = _usage_value(usage, "output_tokens_details")
    reasoning_tokens = _usage_value(output_details, "reasoning_tokens")
    if isinstance(reasoning_tokens, int):
        summary["reasoning_tokens"] = reasoning_tokens

    input_details = _usage_value(usage, "input_tokens_details")
    cached_tokens = _usage_value(input_details, "cached_tokens")
    if isinstance(cached_tokens, int):
        summary["cached_input_tokens"] = cached_tokens
    cache_write_tokens = _usage_value(input_details, "cache_write_tokens")
    if isinstance(cache_write_tokens, int):
        summary["cache_write_tokens"] = cache_write_tokens

    return summary or None


def _summarize_response_metadata(response: object) -> dict[str, object]:
    payload: dict[str, object] = {}
    response_id = getattr(response, "id", None)
    if isinstance(response_id, str) and response_id:
        payload["response_id"] = response_id
    response_status = getattr(response, "status", None)
    if isinstance(response_status, str) and response_status:
        payload["response_status"] = response_status
    usage_summary = _summarize_response_usage(getattr(response, "usage", None))
    if usage_summary is not None:
        payload["usage"] = usage_summary
    output = getattr(response, "output", None)
    if isinstance(output, list):
        payload["output_items"] = len(output)
    return payload


def _get_responses_final_response(stream: object) -> object | None:
    for attr_name in ("get_final_response", "final_response", "response"):
        attr = getattr(stream, attr_name, None)
        if callable(attr):
            try:
                response = attr()
            except TypeError:
                continue
            except Exception:
                return None
            if response is not None:
                return response
        elif attr is not None:
            return attr
    return None


def _summarize_responses_input(input_payload: object) -> dict[str, object]:
    if isinstance(input_payload, str):
        return {"input_kind": "text", "input_chars": len(input_payload)}
    if not isinstance(input_payload, list):
        return {"input_kind": type(input_payload).__name__}

    roles: list[str] = []
    part_types: dict[str, int] = {}
    text_chars = 0
    messages_with_parts = 0
    for message in input_payload:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if isinstance(role, str) and role:
            roles.append(role)
        content = message.get("content")
        if isinstance(content, str):
            text_chars += len(content)
            part_types["text"] = int(part_types.get("text", 0)) + 1
        elif isinstance(content, list):
            messages_with_parts += 1
            for part in content:
                if not isinstance(part, dict):
                    continue
                part_type = str(part.get("type") or "unknown")
                part_types[part_type] = int(part_types.get(part_type, 0)) + 1
                if part_type in ("input_text", "text"):
                    part_text = part.get("text")
                    if isinstance(part_text, str):
                        text_chars += len(part_text)
    return {
        "input_kind": "messages",
        "message_count": len(input_payload),
        "roles": roles[:8],
        "messages_with_parts": messages_with_parts,
        "part_types": part_types,
        "text_chars": text_chars,
    }


def _log_openai_responses_start(
    operation: str,
    *,
    model_id: ModelId,
    request_id: str | None,
    reasoning: ReasoningConfig | None,
    input_payload: object,
    tools: list[dict] | None = None,
    attachments: list[str] | None = None,
    urls: list[str] | None = None,
) -> None:
    try:
        payload: dict[str, object] = {
            "provider": "openai",
            "operation": operation,
            "model_id": model_id,
            **_summarize_responses_input(input_payload),
            "tools_count": len(tools) if isinstance(tools, list) else 0,
            "attachment_count": len(attachments) if isinstance(attachments, list) else 0,
            "url_count": len(urls) if isinstance(urls, list) else 0,
        }
        if isinstance(request_id, str) and request_id:
            payload["request_id"] = request_id
        if isinstance(reasoning, dict):
            effort = reasoning.get("effort")
            if isinstance(effort, str) and effort:
                payload["reasoning_effort"] = effort
        _proxy_url, proxy_source = resolve_proxy_url_from_env()
        if isinstance(proxy_source, str) and proxy_source:
            payload["proxy_source"] = proxy_source
        runtime_log("openai.responses.start", payload)
    except Exception:
        pass


def _log_openai_responses_first_delta(
    operation: str,
    *,
    model_id: ModelId,
    request_id: str | None,
    reasoning: ReasoningConfig | None,
    ttft_ms: int,
    delta_chars: int,
) -> None:
    try:
        payload: dict[str, object] = {
            "provider": "openai",
            "operation": operation,
            "model_id": model_id,
            "ttft_ms": ttft_ms,
            "delta_chars": delta_chars,
        }
        if isinstance(request_id, str) and request_id:
            payload["request_id"] = request_id
        if isinstance(reasoning, dict):
            effort = reasoning.get("effort")
            if isinstance(effort, str) and effort:
                payload["reasoning_effort"] = effort
        runtime_log(
            "openai.responses.first_delta",
            payload,
            level="WARNING" if ttft_ms >= 5000 else "INFO",
        )
    except Exception:
        pass


def _log_openai_responses_complete(
    operation: str,
    *,
    model_id: ModelId,
    request_id: str | None,
    reasoning: ReasoningConfig | None,
    elapsed_ms: int,
    output_chars: int,
    delta_events: int,
    fallback_used: bool,
    event_counts: dict[str, int] | None = None,
    stream: object | None = None,
    response: object | None = None,
) -> None:
    try:
        payload: dict[str, object] = {
            "provider": "openai",
            "operation": operation,
            "model_id": model_id,
            "elapsed_ms": elapsed_ms,
            "output_chars": output_chars,
            "delta_events": delta_events,
            "fallback_used": fallback_used,
        }
        if isinstance(request_id, str) and request_id:
            payload["request_id"] = request_id
        if isinstance(reasoning, dict):
            effort = reasoning.get("effort")
            if isinstance(effort, str) and effort:
                payload["reasoning_effort"] = effort
        if isinstance(event_counts, dict) and event_counts:
            payload["event_counts"] = {key: event_counts[key] for key in sorted(event_counts)[:20]}
        final_response = response if response is not None else _get_responses_final_response(stream)
        if final_response is not None:
            payload.update(_summarize_response_metadata(final_response))
        runtime_log(
            "openai.responses.complete",
            payload,
            level="WARNING" if output_chars == 0 or elapsed_ms >= 15000 else "INFO",
        )
    except Exception:
        pass


def _log_openai_responses_retry(
    operation: str,
    *,
    model_id: ModelId,
    request_id: str | None,
    reasoning: ReasoningConfig | None,
    error: object,
    attempt: int,
    max_attempts: int,
    elapsed_ms: int,
    had_delta: bool,
) -> None:
    try:
        payload: dict[str, object] = {
            "provider": "openai",
            "operation": operation,
            "model_id": model_id,
            "attempt": attempt,
            "max_attempts": max_attempts,
            "elapsed_ms": elapsed_ms,
            "error_type": type(error).__name__,
            "had_delta": had_delta,
        }
        if isinstance(request_id, str) and request_id:
            payload["request_id"] = request_id
        if isinstance(reasoning, dict):
            effort = reasoning.get("effort")
            if isinstance(effort, str) and effort:
                payload["reasoning_effort"] = effort
        runtime_log("openai.responses.retry", payload, level="WARNING")
    except Exception:
        pass


def _log_openai_responses_fallback(
    operation: str,
    *,
    model_id: ModelId,
    request_id: str | None,
    reasoning: ReasoningConfig | None,
    error: object,
    elapsed_ms: int,
    had_delta: bool,
    stream_attempts: int,
    reason: str,
) -> None:
    try:
        payload: dict[str, object] = {
            "provider": "openai",
            "operation": operation,
            "model_id": model_id,
            "elapsed_ms": elapsed_ms,
            "had_delta": had_delta,
            "stream_attempts": stream_attempts,
            "reason": reason,
            "error_type": type(error).__name__,
        }
        if isinstance(request_id, str) and request_id:
            payload["request_id"] = request_id
        if isinstance(reasoning, dict):
            effort = reasoning.get("effort")
            if isinstance(effort, str) and effort:
                payload["reasoning_effort"] = effort
        runtime_log("openai.responses.fallback", payload, level="WARNING")
    except Exception:
        pass


def _log_openai_responses_fallback_skipped(
    operation: str,
    *,
    model_id: ModelId,
    request_id: str | None,
    reasoning: ReasoningConfig | None,
    error: object,
    had_delta: bool,
    reason: str,
) -> None:
    try:
        payload: dict[str, object] = {
            "provider": "openai",
            "operation": operation,
            "model_id": model_id,
            "had_delta": had_delta,
            "reason": reason,
            "error_type": type(error).__name__,
        }
        if isinstance(request_id, str) and request_id:
            payload["request_id"] = request_id
        if isinstance(reasoning, dict):
            effort = reasoning.get("effort")
            if isinstance(effort, str) and effort:
                payload["reasoning_effort"] = effort
        runtime_log("openai.responses.fallback_skipped", payload, level="WARNING")
    except Exception:
        pass


def _extract_openai_response_text(response: object) -> str:
    response_text = getattr(response, "output_text", None)
    if isinstance(response_text, str) and response_text:
        return response_text

    try:
        for item in getattr(response, "output", []) or []:
            if _usage_value(item, "type") != "message":
                continue
            for content in _usage_value(item, "content") or []:
                if _usage_value(content, "type") != "output_text":
                    continue
                text = _usage_value(content, "text")
                if isinstance(text, str) and text:
                    return text
    except Exception:
        return ""
    return ""


_HIDDEN = regex.compile(r"<[A-Z][A-Z0-9_]*_\d+>")


def _has_hidden_details(context: str | None, prompt: str | list) -> bool:
    """A label such as "<PERSON_1>", which the model has to be told about."""
    parts = [prompt] if isinstance(prompt, str) else [part.get("text") for part in prompt if isinstance(part, dict)]
    return any(_HIDDEN.search(text) for text in (context, *parts) if isinstance(text, str))


# From GPT-5.6 on, OpenAI keeps what a request reads for the next one, for a quarter of the price more, and
# then charges a tenth or less for it. It finds a conversation again only at a mark, and only if every
# earlier mark is where it was. So each exchange has one. Without marks, each request would be kept and
# never be found.
_OPENAI_NEEDS_MARKS = regex.compile(r"gpt-(?:5\.6|6)")
_NEXT_EXCHANGE = regex.compile(r"\n(?=User: |New message from the user:\Z)")


def _marked_conversation(context: str) -> list[dict[str, object]]:
    """The conversation so far (lib/chat/context.ts in pryv-chat-ui), word for word, one part per exchange."""
    first, *rest = _NEXT_EXCHANGE.split(context)
    return [
        {"type": "input_text", "text": text}
        if text == "\nNew message from the user:"
        else {"type": "input_text", "text": text, "prompt_cache_breakpoint": {"mode": "explicit"}}
        for text in (first, *(f"\n{exchange}" for exchange in rest))
    ]


def _build_openai_responses_request_kwargs(
    *,
    clean_prompt: str | list,
    context: str | None,
    model_id: ModelId,
    tools: list[dict] | None = None,
    reasoning: ReasoningConfig | None = None,
    attachments: list[str] | None = None,
    include_attachments: bool,
) -> dict[str, object]:
    model = models[model_id]
    instructions = system_prompt(
        tools, about_pryv=model_id not in OLDER_GPT_MODEL_IDS or _has_hidden_details(context, clean_prompt)
    )
    request_kwargs: dict[str, object] = {
        "model": model["id"],
        # Providers keep Responses API input and output for 30 days unless told
        # otherwise. History is resent on every turn, so nothing relies on it.
        "store": False,
    }
    has_marks = bool(_OPENAI_NEEDS_MARKS.match(model["id"]))
    if has_marks:
        request_kwargs["extra_body"] = {"prompt_cache_options": {"mode": "explicit"}}

    if isinstance(clean_prompt, list):
        openai_content = []
        pdf_count = 0
        pdf_skipped = 0
        try:
            for part in clean_prompt:
                if not isinstance(part, dict):
                    openai_content.append(part)
                    continue
                ptype = part.get("type")
                if ptype == "input_pdf":
                    b64 = part.get("base64")
                    if isinstance(b64, str) and b64:
                        data_url = f"data:application/pdf;base64,{b64}"
                        file_part = {
                            "type": "input_file",
                            "file_data": data_url,
                            "filename": _provider_pdf_filename(pdf_count + 1),
                        }
                        openai_content.append(file_part)
                        pdf_count += 1
                    else:
                        dbg(
                            "openai_pdf_skipped_invalid_base64",
                            {"base64_type": type(b64).__name__, "is_empty": not b64},
                        )
                        pdf_skipped += 1
                elif ptype == "input_csv":
                    openai_content.append({"type": "input_text", "text": part.get("text") or ""})
                else:
                    openai_content.append(_strip_internal_keys_from_part(part))
            if pdf_count > 0:
                dbg("openai_pdf_conversion", {"count": pdf_count})
            if pdf_skipped > 0:
                dbg("openai_pdf_conversion_skipped", {"skipped": pdf_skipped})
            try:
                content_summary = []
                for i, item in enumerate(openai_content):
                    if isinstance(item, dict):
                        item_type = item.get("type", "unknown")
                        if item_type == "input_file":
                            file_len = len(str(item.get("file_data", "")))
                            content_summary.append(f"[{i}]: input_file (file_len={file_len})")
                        else:
                            content_summary.append(f"[{i}]: {item_type}")
                    else:
                        content_summary.append(f"[{i}]: {type(item).__name__}")
                dbg("openai_content_structure", {"parts": len(openai_content), "structure": content_summary})
            except Exception:
                pass
        except Exception as e:
            dbg("openai_pdf_conversion_error", str(e))
            openai_content = clean_prompt

        msgs: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": instructions},
        ]
        if context and has_marks:
            openai_content = [*_marked_conversation(context), *openai_content]
        elif context:
            msgs.insert(1, {"role": "assistant", "content": context})
        msgs.append({"role": "user", "content": openai_content})  # type: ignore[arg-type]
        request_kwargs["input"] = msgs

        try:
            user_msg = msgs[-1] if msgs else None
            if user_msg:
                user_content = user_msg.get("content")
                if isinstance(user_content, list):
                    content_detail = []
                    for idx, item in enumerate(user_content):
                        if isinstance(item, dict):
                            item_keys = list(item.keys())
                            item_types = {k: type(v).__name__ for k, v in item.items()}
                            if item.get("type") == "input_file" and "file_data" in item:
                                file_data = str(item["file_data"])
                                preview = file_data[:100] + "..." if len(file_data) > 100 else file_data
                                content_detail.append(
                                    {
                                        "index": idx,
                                        "type": item.get("type"),
                                        "keys": item_keys,
                                        "value_types": item_types,
                                        "file_data_preview": preview,
                                    }
                                )
                            else:
                                content_detail.append(
                                    {
                                        "index": idx,
                                        "type": item.get("type"),
                                        "keys": item_keys,
                                        "value_types": item_types,
                                    }
                                )
                    dbg(
                        "openai_request_detail",
                        {
                            "total_messages": len(msgs),
                            "user_content_type": "list",
                            "user_content_items": len(user_content),
                            "content_detail": content_detail,
                        },
                    )
        except Exception as e:
            dbg("openai_request_logging_error", str(e))
    else:
        if context and has_marks:
            question = {"type": "input_text", "text": f"\n\n{clean_prompt}"}
            request_kwargs["input"] = [{"role": "user", "content": [*_marked_conversation(context), question]}]
        else:
            request_kwargs["input"] = f"{context}\n\n{clean_prompt}" if context else clean_prompt
        request_kwargs["instructions"] = instructions

    try:
        if tools and models[model_id].get("supports_web_search"):
            request_kwargs["tools"] = tools
    except Exception:
        pass
    if model_id in GPT_REASONING_MODEL_IDS and reasoning:
        request_kwargs["reasoning"] = reasoning

    if include_attachments:
        try:
            if isinstance(attachments, list) and attachments:
                att = [{"file_id": fid} for fid in attachments if isinstance(fid, str) and fid]
                if att:
                    dbg("openai_attachments", {"count": len(att)})
                    request_kwargs["attachments"] = att
        except Exception:
            pass

    return request_kwargs


def get_analyzer() -> AnalyzerEngine:
    # Text, pictures and PDFs share one analyzer. A second copy of the language
    # model costs every worker about 250 MB.
    return _get_presidio_analyzer()


def _grok_search_tools(tools: list[dict] | None) -> list[dict] | None:
    """
    Return the search tool payload xAI expects when web/x search is requested.
    """
    if not tools:
        return None
    try:
        has_search = False
        for t in tools:
            tool_type = t.get("type") if isinstance(t, dict) else t
            if isinstance(tool_type, str) and tool_type in ("web_search", "x_search"):
                has_search = True
                break
    except Exception:
        return None
    if not has_search:
        return None
    return [{"type": "web_search"}, {"type": "x_search"}]


# With store=False alone xAI does not keep the response, but it still keeps the model's reasoning.
# Asking for it in encrypted form is what turns that off.
_XAI_PRIVACY: dict[str, object] = {"store": False, "include": ["reasoning.encrypted_content"]}


def _xai_image_part(url: str) -> dict[str, str]:
    return {"type": "input_image", "image_url": url, "detail": "auto"}


def validate_and_compress_image_for_xai(base64_image: str, max_size_bytes: int = 20 * 1024 * 1024) -> str:
    """
    Validate and compress a base64-encoded image for xAI API.
    
    xAI has a 20 MiB limit per image. If the image exceeds this limit,
    it will be resized and compressed to fit within the limit.
    
    Args:
        base64_image: Base64-encoded image string (without data URL prefix)
        max_size_bytes: Maximum allowed size in bytes (default: 20 MiB)
    
    Returns:
        Base64-encoded image string that fits within the size limit
    """
    import base64
    from io import BytesIO
    from PIL import Image
    
    try:
        # Decode to get actual byte size
        image_bytes = base64.b64decode(base64_image)
        current_size = len(image_bytes)
        
        # If within limit, return as-is
        if current_size <= max_size_bytes:
            return base64_image
        
        # Image is too large - need to compress/resize
        dbg("xai_image_too_large", {
            "current_size_mb": round(current_size / (1024 * 1024), 2),
            "max_size_mb": round(max_size_bytes / (1024 * 1024), 2)
        })
        
        # Load image
        image = open_image(image_bytes)
        
        # Start with current dimensions and gradually reduce
        width, height = image.size
        quality = 85  # Start with good quality
        
        # Try reducing quality first
        while quality >= 50:
            output = BytesIO()
            image.save(output, format='JPEG', quality=quality, optimize=True)
            compressed_bytes = output.getvalue()
            
            if len(compressed_bytes) <= max_size_bytes:
                compressed_b64 = base64.b64encode(compressed_bytes).decode('utf-8')
                dbg("xai_image_compressed", {
                    "original_size_mb": round(current_size / (1024 * 1024), 2),
                    "compressed_size_mb": round(len(compressed_bytes) / (1024 * 1024), 2),
                    "quality": quality,
                    "dimensions": f"{width}x{height}"
                })
                return compressed_b64
            
            quality -= 10
        
        # If quality reduction wasn't enough, resize the image
        scale_factor = 0.8
        while width > 100 and height > 100:
            width = int(width * scale_factor)
            height = int(height * scale_factor)
            resized_image = image.resize((width, height), Image.Resampling.LANCZOS)
            
            # Try with reasonable quality
            for q in [85, 75, 65, 55]:
                output = BytesIO()
                resized_image.save(output, format='JPEG', quality=q, optimize=True)
                compressed_bytes = output.getvalue()
                
                if len(compressed_bytes) <= max_size_bytes:
                    compressed_b64 = base64.b64encode(compressed_bytes).decode('utf-8')
                    dbg("xai_image_resized_and_compressed", {
                        "original_size_mb": round(current_size / (1024 * 1024), 2),
                        "compressed_size_mb": round(len(compressed_bytes) / (1024 * 1024), 2),
                        "original_dimensions": f"{image.size[0]}x{image.size[1]}",
                        "new_dimensions": f"{width}x{height}",
                        "quality": q
                    })
                    return compressed_b64
        
        # Last resort: very aggressive compression
        output = BytesIO()
        tiny_image = image.resize((width, height), Image.Resampling.LANCZOS)
        tiny_image.save(output, format='JPEG', quality=50, optimize=True)
        compressed_bytes = output.getvalue()
        compressed_b64 = base64.b64encode(compressed_bytes).decode('utf-8')
        
        dbg("xai_image_aggressive_compression", {
            "final_size_mb": round(len(compressed_bytes) / (1024 * 1024), 2),
            "dimensions": f"{width}x{height}"
        })
        
        return compressed_b64
        
    except Exception as e:
        dbg("xai_image_compression_error", str(e))
        # On error, return original (will likely fail but better than crashing)
        return base64_image


# Han, kana and Thai are written without spaces and Korean particles join the word before them,
# so only other letters and digits can make a longer word. Arabic writes "and Sara" as one word.
_JOINED = r"[\p{L}\p{M}\p{N}--\p{Han}--\p{Hiragana}--\p{Katakana}--\p{Hangul}--\p{Thai}]"
_INSIDE_WORD = regex.compile(rf"(?<={_JOINED})(?<!(?<!{_JOINED})[وفبلك])(?={_JOINED})", regex.V1)


def _replace_hidden(text: str, spans: list[tuple[int, int]], labels: dict[str, str]) -> str:
    """Replace the detected spans and every other whole-word repeat of a hidden value. Replacing
    the value everywhere would also turn "STATUS" into "STAT<LOCATION_1>"."""
    first_characters = {value[0] for value in labels}
    lengths = sorted({len(value) for value in labels}, reverse=True)

    pieces, copied = [], 0
    for start, end in [*sorted(spans), (len(text), len(text))]:
        index = copied
        while index < start:
            for length in lengths if text[index] in first_characters and not _INSIDE_WORD.match(text, index) else ():
                value = text[index:index + length]
                if value in labels and index + length <= start and not _INSIDE_WORD.match(text, index + length):
                    pieces += [text[copied:index], labels[value]]
                    index = copied = index + len(value)
                    break
            else:
                index += 1
        pieces += [text[copied:start], labels.get(text[start:end], "")]
        copied = end
    return "".join(pieces)


def _stands_in(texts: str, value: str) -> bool:
    """Is the value in the texts, and not only as a part of a longer word?"""
    start = texts.find(value)
    while start >= 0 and (_INSIDE_WORD.match(texts, start) or _INSIDE_WORD.match(texts, start + len(value))):
        start = texts.find(value, start + 1)
    return start >= 0


def anonymize_prompt(prompt: str, entities: list[str] | None = None):
    """
    Anonymize PII in a text prompt using Microsoft Presidio.
    
    Args:
        prompt: The text to anonymize
        entities: Optional list of specific entity types to redact. If None, uses default list.
    
    Returns:
        dict with "clean_prompt" and "pii_parameters"
    """
    t0 = time.time()
    try:
        dbg(
            "privacy_step",
            {
                "step": "anonymize_prompt_start",
                "prompt_length": len(prompt or ""),
                "custom_entities": entities is not None,
            },
        )
    except Exception:
        pass
    
    # Use provided entities or fall back to a conservative default list of
    # high-confidence identifiers. Broader entity types such as PERSON/URL can
    # still be requested explicitly via piiEntities, but they are too noisy to
    # enable by default on free-form prompts.
    if entities is None:
        entities = [
            # fmt: off
            # High-confidence entity list enabled by default
            # Global
            "CREDIT_CARD",                   # Credit card numbers
            "CRYPTO",                        # Crypto wallet (Bitcoin)
            "EMAIL_ADDRESS",                 # Email addresses
            "IBAN_CODE",                     # International bank accounts
            "IP_ADDRESS",                    # IP addresses
            "PHONE_NUMBER",                  # Phone numbers
            "MEDICAL_LICENSE",               # Medical license numbers
            # USA
            "US_BANK_NUMBER",                # US bank accounts
            "US_DRIVER_LICENSE",             # US driver licenses
            "US_ITIN",                       # US Taxpayer ID
            "US_PASSPORT",                   # US passports
            "US_SSN",                        # US Social Security
            "US_EIN",                        # US Employer ID
            # UK
            "UK_NHS",                        # UK health numbers
            "UK_NINO",                       # UK insurance numbers
            # Custom (from pii_recognizers.py)
            "ADDRESS",                       # Street addresses
            "CREDIT_CARD_LAST4",             # Card last 4 digits
            "RECEIPT_NUMBER",                # Invoice numbers
            "SECRET",                        # API keys, tokens, private keys, passwords
            # fmt: on
        ]
    
    from pii_recognizers import REDACTION_VISIBLE, analyze_private_text

    results = analyze_private_text(
        get_analyzer(), prompt,
        entities=entities,
        language="en",
    )
    if visible := REDACTION_VISIBLE.get():
        results = [result for result in results if not _stands_in(visible, prompt[result.start:result.end])]

    # Sort by score so that most credible get replaced first.
    results.sort(key=lambda result: result.score, reverse=True)

    # Count and link the same pieces of text to the same label,
    # for example, linking all instances of "Hagrid" to <PERSON_1>.
    text_replacements = {}
    entity_counts = {}
    written_labels = set(regex.findall(r"<\w+_\d+>", prompt))
    for result in results:
        sensitive_text: str = prompt[result.start : result.end] or ""

        if sensitive_text == "":
            continue

        # Do not increment count if already got this piece of text covered.
        if sensitive_text in text_replacements:
            continue

        curr_count = entity_counts.get(result.entity_type, 0)
        curr_count += 1
        new_label = f"<{result.entity_type}_{curr_count}>"
        while new_label in written_labels:
            curr_count += 1
            new_label = f"<{result.entity_type}_{curr_count}>"

        text_replacements[sensitive_text] = new_label
        entity_counts[result.entity_type] = curr_count

    clean_prompt = _replace_hidden(prompt, [(r.start, r.end) for r in results], text_replacements)

    pii_replacements = swap_dict_keys_values(text_replacements)

    try:
        elapsed_ms = int((time.time() - t0) * 1000)
        dbg(
            "privacy_step",
            {
                "step": "anonymize_prompt_complete",
                "elapsed_ms": elapsed_ms,
                "detected": {k: v for k, v in entity_counts.items() if k},
                "placeholders_created": len(pii_replacements),
            },
        )
    except Exception:
        pass

    return {
        "clean_prompt": clean_prompt,
        "pii_parameters": pii_replacements,
    }


# What the provider counted for an answer, by request id, until the plan is charged.
_ANSWER_COSTS: OrderedDict[str, float] = OrderedDict()
_ANSWER_COSTS_LOCK = threading.Lock()
_ANSWER_COSTS_MAX_ENTRIES = 1024
# A search costs this beside its tokens ($10 per 1,000 calls at OpenAI on 2026-12-29).
SEARCH_USD = 0.01
# xAI reports the exact cost. It charges for every post that a search on X returns, which nothing else shows.
_USD_TICKS = 10_000_000_000
# From GPT-5.6 on, OpenAI charges this much more for input that it keeps for the next request.
_CACHE_WRITE_FACTOR = 1.25


def _note_answer_cost(request_id: str | None, model_id: ModelId, event: object) -> None:
    """Keep the cost of a finished answer. The provider's own count also has what no text here shows:
    hidden reasoning, files, earlier messages and what a search read."""
    response = _usage_value(event, "response")
    usage = _summarize_response_usage(_usage_value(response, "usage")) or {}
    read, written = usage.get("input_tokens"), usage.get("output_tokens")
    if not request_id or not isinstance(read, int) or not isinstance(written, int):
        return
    exact = _usage_value(_usage_value(response, "usage"), "cost_in_usd_ticks")
    output = _usage_value(response, "output")
    searches = sum(
        str(_usage_value(item, "type")).endswith("search_call") for item in (output if isinstance(output, list) else [])
    )
    model = models[normalize_model_id(model_id)]  # type: ignore[index]
    known, kept = usage.get("cached_input_tokens") or 0, usage.get("cache_write_tokens") or 0
    known_share = model.get("cached_input_price", model["input_price"]) / model["input_price"]
    # As many new words at the full price as this request costs.
    paid_as = read - known - kept + known * known_share + kept * _CACHE_WRITE_FACTOR
    cost = (
        calculate_price_for_text("", "input", model_id, token_count=read) * paid_as / max(read, 1)
        + calculate_price_for_text("", "output", model_id, token_count=written, prompt_tokens=read)
        + searches * SEARCH_USD
    )
    with _ANSWER_COSTS_LOCK:
        _ANSWER_COSTS[request_id] = exact / _USD_TICKS if isinstance(exact, int) else cost
        while len(_ANSWER_COSTS) > _ANSWER_COSTS_MAX_ENTRIES:
            _ANSWER_COSTS.popitem(last=False)


def take_answer_cost(request_id: str | None) -> float:
    """The noted cost in USD, once. 0 for an answer that was stopped, or whose provider reports nothing."""
    with _ANSWER_COSTS_LOCK:
        return _ANSWER_COSTS.pop(request_id, 0.0) if request_id else 0.0


_GEMINI_METADATA_LOCK = threading.Lock()
_GEMINI_METADATA_MAX_ENTRIES = 1024
_GEMINI_METADATA_TTL_MS = 10 * 60 * 1000
GEMINI_METADATA_CACHE: OrderedDict[str, dict] = OrderedDict()


def set_gemini_metadata(request_id: str, data: dict, owner_user_id: str | None = None):
    try:
        payload = {k: v for k, v in dict(data or {}).items() if k not in ("_owner_user_id", "owner_user_id")}
        now_ms = int(time.time() * 1000)
        entry = {
            "created": now_ms,
            "data": payload,
            "_owner_user_id": owner_user_id if isinstance(owner_user_id, str) and owner_user_id else None,
        }
        with _GEMINI_METADATA_LOCK:
            GEMINI_METADATA_CACHE[request_id] = entry
            GEMINI_METADATA_CACHE.move_to_end(request_id)
            cutoff = now_ms - _GEMINI_METADATA_TTL_MS
            while GEMINI_METADATA_CACHE:
                oldest_key, oldest_val = next(iter(GEMINI_METADATA_CACHE.items()))
                if int(oldest_val.get("created", 0)) < cutoff or len(GEMINI_METADATA_CACHE) > _GEMINI_METADATA_MAX_ENTRIES:
                    GEMINI_METADATA_CACHE.pop(oldest_key, None)
                else:
                    break
        try:
            dbg("gemini_metadata_set", {"request_id": request_id, "keys": list(payload.keys())})
        except Exception:
            pass
    except Exception:
        pass


def get_gemini_metadata(request_id: str, *, include_owner: bool = False) -> dict | None:
    try:
        with _GEMINI_METADATA_LOCK:
            item = GEMINI_METADATA_CACHE.get(request_id)
            if not item:
                return None
            # 10 min TTL
            if (int(time.time() * 1000) - int(item.get("created", 0))) > _GEMINI_METADATA_TTL_MS:
                GEMINI_METADATA_CACHE.pop(request_id, None)
                evicted = True
            else:
                evicted = False
                GEMINI_METADATA_CACHE.move_to_end(request_id)
        if evicted:
            try:
                dbg("gemini_metadata_evicted", {"request_id": request_id})
            except Exception:
                pass
            return None
        data = dict(item.get("data") or {})
        if include_owner:
            owner = item.get("_owner_user_id")
            if owner:
                data["_owner_user_id"] = owner
        return data
    except Exception:
        return None


def _coerce_event_payload(event):
    if event is None:
        return None
    if isinstance(event, dict):
        return event
    for attr in ("model_dump", "to_dict", "dict"):
        method = getattr(event, attr, None)
        if callable(method):
            try:
                payload = method()
                if isinstance(payload, dict):
                    return payload
            except Exception:
                pass
    try:
        payload = vars(event)
        if isinstance(payload, dict):
            return payload
    except Exception:
        pass
    return None


def _extract_event_text(event) -> str:
    payload = _coerce_event_payload(event)
    if not isinstance(payload, dict):
        return ""

    fragments: list[str] = []
    text_keys = {"delta", "output_text", "text", "textDelta", "text_delta"}
    ignored_scalar_keys = {
        "type",
        "id",
        "role",
        "name",
        "status",
        "model",
        "object",
        "finish_reason",
        "stop_reason",
    }

    def visit(value, key=None):
        if isinstance(value, str):
            if key in text_keys:
                fragments.append(value)
            return
        if isinstance(value, dict):
            for child_key, child_value in value.items():
                if isinstance(child_value, str) and child_key in ignored_scalar_keys:
                    continue
                visit(child_value, child_key)
            return
        if isinstance(value, list):
            for item in value:
                visit(item, key)

    visit(payload)
    return "".join(fragments)


def _extract_responses_stream_final_text(stream) -> str:
    for attr in ("get_final_text",):
        method = getattr(stream, attr, None)
        if callable(method):
            try:
                text = method()
                if isinstance(text, str) and text.strip():
                    return text
            except Exception:
                pass

    for attr in ("get_final_response", "get_final_completion", "get_final_result"):
        method = getattr(stream, attr, None)
        if callable(method):
            try:
                response = method()
                text = _extract_event_text(response)
                if text.strip():
                    return text
            except Exception:
                pass

    response = getattr(stream, "final_response", None)
    if response is not None:
        text = _extract_event_text(response)
        if text.strip():
            return text

    return ""


def _anthropic_stop_reason(stream) -> str:
    try:
        return str(getattr(stream.get_final_message(), "stop_reason", None) or "unknown")
    except Exception:
        return "unknown"


def _extract_anthropic_final_text(stream) -> str:
    for attr in ("get_final_text",):
        method = getattr(stream, attr, None)
        if callable(method):
            try:
                text = method()
                if isinstance(text, str) and text.strip():
                    return text
            except Exception:
                pass

    final_message = None
    method = getattr(stream, "get_final_message", None)
    if callable(method):
        try:
            final_message = method()
        except Exception:
            final_message = None
    if final_message is None:
        final_message = getattr(stream, "final_message", None)

    if isinstance(final_message, str) and final_message.strip():
        return final_message

    payload = _coerce_event_payload(final_message)
    if not isinstance(payload, dict):
        return ""

    parts = payload.get("content") or []
    if not isinstance(parts, list):
        return ""

    return "".join(
        part.get("text", "")
        for part in parts
        if isinstance(part, dict) and isinstance(part.get("text"), str)
    )


def stream_ai_response(
    clean_prompt: str | list,
    model_id: ModelId,
    context: str | None,
    tools: list[dict] | None = None,
    attachments: list[str] | None = None,
    urls: list[str] | None = None,
    request_id: str | None = None,
    reasoning: ReasoningConfig | None = None,
    owner_user_id: str | None = None,
):
    assert_inference_allowed()
    if _on_sandbox_host():
        yield SANDBOX_ANSWER.split(" ")
        return
    model_id = normalize_model_id(model_id)  # type: ignore[assignment]
    model = models[model_id]
    clean_prompt = _without_attachment_names(clean_prompt)

    buffer = ""
    # Use short phrase-sized chunks by default. Word-at-a-time flushing creates
    # excessive SSE and payment-control overhead, especially on MPP streams.
    try:
        min_buffer_length_for_manip = max(8, int(os.environ.get("STREAM_MIN_BUFFER_CHARS", "24")))
    except Exception:
        min_buffer_length_for_manip = 24
    try:
        stream_flush_ms = max(0, int(os.environ.get("STREAM_FLUSH_MS", "40")))
        if stream_flush_ms > 250:
            stream_flush_ms = 250
    except Exception:
        stream_flush_ms = 40
    try:
        eager_first_chunk = os.environ.get("STREAM_EAGER_FIRST_CHUNK", "1") == "1"
    except Exception:
        eager_first_chunk = True
    last_flush_ts = time.monotonic()
    first_flush_pending = eager_first_chunk

    def _maybe_flush_buffer(buf: str, *, force: bool = False) -> tuple[str, list[str] | None]:
        nonlocal last_flush_ts, first_flush_pending
        if not buf:
            return buf, None
        now_ts = time.monotonic()
        has_space = " " in buf
        should_flush = force or (
            has_space
            and (
                first_flush_pending
                or len(buf) >= min_buffer_length_for_manip
                or (stream_flush_ms > 0 and (now_ts - last_flush_ts) * 1000 >= stream_flush_ms)
            )
        )
        if not should_flush:
            return buf, None
        words = buf.split(" ")
        last_word = words.pop() or ""
        if words and any(w.strip() for w in words):
            last_flush_ts = now_ts
            first_flush_pending = False
            return last_word, words
        return buf, None  # only spaces so far: keep them, they may be indentation

    # Determine if this is a multimodal input (parts) or plain text
    is_multimodal = isinstance(clean_prompt, list)

    # Normalize any legacy image_url objects when multimodal
    try:
        if is_multimodal:
            normalized_parts = []
            for part in clean_prompt:  # type: ignore[assignment]
                if isinstance(part, dict) and part.get("type") == "input_image":
                    iu = part.get("image_url")
                    if isinstance(iu, dict):
                        url = iu.get("url")
                        if isinstance(url, str) and url:
                            detail = part.get("detail") or iu.get("detail") or "auto"
                            part = {**part, "image_url": url, "detail": detail}
                normalized_parts.append(part)
            clean_prompt = normalized_parts  # type: ignore[assignment]
    except Exception:
        pass

    # Prefer data: URLs for images by default (convert https:// to inline base64 fail-closed)
    if is_multimodal and isinstance(clean_prompt, list):
        from utils import redact_base64_image
        converted_parts = []
        for part in clean_prompt:  # type: ignore[assignment]
            if isinstance(part, dict) and part.get("type") == "input_image":
                iu = part.get("image_url")
                url = iu.get("url") if isinstance(iu, dict) else iu
                if isinstance(url, str) and url.startswith("https://"):
                    b64, media_type = fetch_image_to_base64(url)
                    if not b64 or not media_type:
                        raise RuntimeError("Failed to fetch remote image securely")
                    if not part.get("_pryv_image_redacted"):
                        b64 = redact_base64_image(b64)
                        media_type = image_media_type(b64)
                    # Compress for xAI to avoid 20 MiB limit (PNG can be 5-10x larger than JPEG)
                    if model["provider"] == "xai":
                        b64 = validate_and_compress_image_for_xai(b64)
                        media_type = image_media_type(b64)
                    data_url = f"data:{media_type};base64,{b64}"
                    detail = part.get("detail") or (iu.get("detail") if isinstance(iu, dict) else None) or "auto"
                    part = {
                        "type": "input_image",
                        "image_url": data_url,
                        "detail": detail,
                        "_pryv_image_redacted": True,
                    }
            converted_parts.append(part)
        clean_prompt = converted_parts  # type: ignore[assignment]

    # Token-based trimming for context string
    if context:
        target_tokens = max(1, CONTEXT_TOKEN_BUDGET - 2000)
        try:
            if models[model_id]["provider"] in ("openai", "xai"):
                enc = _get_tiktoken_encoding(model_id if models[model_id]["provider"] == "openai" else "o200k_base")
                tokens = enc.encode(context)
                if len(tokens) > target_tokens:
                    tokens = tokens[-target_tokens:]
                    context = enc.decode(tokens)
            else:
                approx_tokens = int(len(context) / 4)
                if approx_tokens > target_tokens:
                    approx_chars = target_tokens * 4
                    context = context[-approx_chars:]
        except Exception as e:
            dbg("token-based context trim failed; using original context size", e)

    # Configure streaming with secure client
    stream_start_ts = time.time()
    ttft_logged = False
    # Pre-stream diagnostics: report multimodal usage
    try:
        has_input_images = False
        total_parts = 0
        if is_multimodal and isinstance(clean_prompt, list):
            total_parts = len(clean_prompt)
            for part in clean_prompt:
                if isinstance(part, dict) and part.get("type") == "input_image":
                    has_input_images = True
                    break
        dbg(
            "vision_stream",
            {
                "provider": model.get("provider"),
                "model_id": model.get("id"),
                "has_input_images": has_input_images,
                "total_parts": total_parts,
            },
        )
    except Exception:
        pass

    if model["provider"] == "openai":
        ai = _get_openai_client(
            api_key=model["api_key"],
            base_url=model["base_url"],
        )
        stream_kwargs = _build_openai_responses_request_kwargs(
            clean_prompt=clean_prompt,
            context=context,
            model_id=model_id,
            tools=tools,
            reasoning=reasoning,
            attachments=attachments,
            include_attachments=True,
        )
        attachments_present = bool(
            isinstance(attachments, list) and any(isinstance(fid, str) and fid for fid in attachments)
        )

        event_counts: dict[str, int] = {}
        output_chars = 0
        delta_events = 0
        fallback_used = False
        _log_openai_responses_start(
            "stream",
            model_id=model_id,
            request_id=request_id,
            reasoning=reasoning,
            input_payload=stream_kwargs.get("input"),
            tools=stream_kwargs.get("tools"),
            attachments=attachments if isinstance(attachments, list) else None,
            urls=urls if isinstance(urls, list) else None,
        )

        stream_attempt = 1
        while True:
            try:
                with ai.responses.stream(**stream_kwargs) as stream:
                    saw_text = False
                    fallback_text = ""
                    unhandled_event_types: set[str] = set()
                    for event in stream:
                        # The Responses API emits semantic events. We accumulate text deltas.
                        evt_type = getattr(event, "type", None)
                        if isinstance(evt_type, str) and evt_type:
                            event_counts[evt_type] = int(event_counts.get(evt_type, 0)) + 1
                        if evt_type in ("response.completed", "response.incomplete"):
                            _note_answer_cost(request_id, model_id, event)
                        if evt_type in ("response.error", "error"):
                            # Bubble up errors gracefully by raising after loop ends
                            event_error = getattr(event, "error", "stream error")
                            _log_openai_responses_error(
                                "stream",
                                model_id=model_id,
                                request_id=request_id,
                                reasoning=reasoning,
                                error=event_error,
                            )
                            raise RuntimeError(event_error)

                        delta_text = ""
                        if evt_type in _ALLOWED_TEXT_DELTA_EVENT_TYPES:
                            delta_text = (
                                getattr(event, "delta", "")
                                or getattr(event, "output_text", "")
                                or _extract_event_text(event)
                            )
                        else:
                            if evt_type in ("response.completed", "response.output_text.done", "response.content_part.done"):
                                candidate_text = _extract_event_text(event)
                                if candidate_text and len(candidate_text) > len(fallback_text):
                                    fallback_text = candidate_text
                            if isinstance(evt_type, str):
                                unhandled_event_types.add(evt_type)

                        if delta_text:
                            saw_text = True
                            buffer += delta_text

                            output_chars += len(delta_text)
                            delta_events += 1
                            if not ttft_logged and delta_text:
                                ttft_ms = int((time.time() - stream_start_ts) * 1000)
                                dbg("TTFT (Responses)", f"{ttft_ms}ms")
                                _log_openai_responses_first_delta(
                                    "stream",
                                    model_id=model_id,
                                    request_id=request_id,
                                    reasoning=reasoning,
                                    ttft_ms=ttft_ms,
                                    delta_chars=len(delta_text),
                                )
                                ttft_logged = True

                            buffer, words = _maybe_flush_buffer(buffer)
                            if words:
                                yield words
                    # Ensure we read to completion for responses.stream
                    try:
                        stream.until_done()
                    except Exception:
                        pass

                    if not saw_text and not buffer:
                        final_text = _extract_responses_stream_final_text(stream)
                        if final_text and len(final_text) > len(fallback_text):
                            fallback_text = final_text

                    if not saw_text and not buffer and fallback_text:
                        buffer += fallback_text
                        fallback_used = True
                        output_chars += len(fallback_text)
                        try:
                            dbg(
                                "responses_stream_final_text_fallback",
                                {"provider": model["provider"], "model_id": model["id"], "chars": len(fallback_text)},
                            )
                        except Exception:
                            pass
                    elif not saw_text and unhandled_event_types:
                        try:
                            dbg(
                                "responses_stream_unhandled_events",
                                {
                                    "provider": model["provider"],
                                    "model_id": model["id"],
                                    "event_types": sorted(unhandled_event_types),
                                },
                            )
                        except Exception:
                            pass

                    _log_openai_responses_complete(
                        "stream",
                        model_id=model_id,
                        request_id=request_id,
                        reasoning=reasoning,
                        elapsed_ms=int((time.time() - stream_start_ts) * 1000),
                        output_chars=output_chars,
                        delta_events=delta_events,
                        fallback_used=fallback_used,
                        event_counts=event_counts,
                        stream=stream,
                    )
                break
            except _OPENAI_STREAM_RETRYABLE_ERRORS as e:
                had_delta = bool(ttft_logged or delta_events > 0 or output_chars > 0 or buffer)
                should_retry = (
                    model_id in GPT_REASONING_MODEL_IDS
                    and stream_attempt < _OPENAI_STREAM_MAX_ATTEMPTS
                    and not had_delta
                )
                if should_retry:
                    _log_openai_responses_retry(
                        "stream",
                        model_id=model_id,
                        request_id=request_id,
                        reasoning=reasoning,
                        error=e,
                        attempt=stream_attempt,
                        max_attempts=_OPENAI_STREAM_MAX_ATTEMPTS,
                        elapsed_ms=int((time.time() - stream_start_ts) * 1000),
                        had_delta=had_delta,
                    )
                    stream_attempt += 1
                    buffer = ""
                    last_flush_ts = time.monotonic()
                    first_flush_pending = eager_first_chunk
                    event_counts = {}
                    output_chars = 0
                    delta_events = 0
                    fallback_used = False
                    continue
                should_attempt_create_fallback = (
                    model_id in GPT_REASONING_MODEL_IDS
                    and stream_attempt >= _OPENAI_STREAM_MAX_ATTEMPTS
                    and not had_delta
                )
                if should_attempt_create_fallback:
                    if attachments_present:
                        _log_openai_responses_fallback_skipped(
                            "create_fallback",
                            model_id=model_id,
                            request_id=request_id,
                            reasoning=reasoning,
                            error=e,
                            had_delta=had_delta,
                            reason="attachments_present",
                        )
                    else:
                        _log_openai_responses_fallback(
                            "create_fallback",
                            model_id=model_id,
                            request_id=request_id,
                            reasoning=reasoning,
                            error=e,
                            elapsed_ms=int((time.time() - stream_start_ts) * 1000),
                            had_delta=had_delta,
                            stream_attempts=stream_attempt,
                            reason="stream_retry_exhausted_pre_first_token",
                        )
                        fallback_ai = _get_openai_client(
                            api_key=model["api_key"],
                            base_url=model["base_url"],
                        )
                        create_kwargs = _build_openai_responses_request_kwargs(
                            clean_prompt=clean_prompt,
                            context=context,
                            model_id=model_id,
                            tools=tools,
                            reasoning=reasoning,
                            attachments=None,
                            include_attachments=False,
                        )
                        _log_openai_responses_start(
                            "create_fallback",
                            model_id=model_id,
                            request_id=request_id,
                            reasoning=reasoning,
                            input_payload=create_kwargs.get("input"),
                            tools=create_kwargs.get("tools"),
                            attachments=None,
                            urls=urls if isinstance(urls, list) else None,
                        )
                        create_started_at = time.time()
                        try:
                            response = fallback_ai.responses.create(**create_kwargs)
                            _note_answer_cost(request_id, model_id, {"response": response})
                            response_text = _extract_openai_response_text(response)
                            if not response_text.strip():
                                raise RuntimeError("OpenAI create fallback returned empty output")
                            _log_openai_responses_complete(
                                "create_fallback",
                                model_id=model_id,
                                request_id=request_id,
                                reasoning=reasoning,
                                elapsed_ms=int((time.time() - create_started_at) * 1000),
                                output_chars=len(response_text),
                                delta_events=0,
                                fallback_used=False,
                                response=response,
                            )
                            buffer += response_text
                            output_chars = len(response_text)
                            while True:
                                buffer, words = _maybe_flush_buffer(buffer)
                                if not words:
                                    break
                                yield words
                            break
                        except Exception as fallback_error:
                            _log_openai_responses_error(
                                "create_fallback",
                                model_id=model_id,
                                request_id=request_id,
                                reasoning=reasoning,
                                error=fallback_error,
                            )
                            raise
                _log_openai_responses_error(
                    "stream",
                    model_id=model_id,
                    request_id=request_id,
                    reasoning=reasoning,
                    error=e,
                )
                raise
            except Exception as e:
                _log_openai_responses_error(
                    "stream",
                    model_id=model_id,
                    request_id=request_id,
                    reasoning=reasoning,
                    error=e,
                )
                raise
    elif model["provider"] == "anthropic":
        # Build Anthropic content blocks
        content_blocks: list[dict] = []
        if isinstance(clean_prompt, list):
            # multimodal parts
            from utils import redact_base64_image
            if isinstance(context, str) and context:
                content_blocks.append({"type": "text", "text": context})
            appended_pdfs = 0
            for part in clean_prompt:  # type: ignore[assignment]
                if not isinstance(part, dict):
                    continue
                ptype = part.get("type")
                if ptype == "input_text":
                    content_blocks.append({"type": "text", "text": part.get("text", "")})
                elif ptype == "input_csv":
                    csv_text = part.get("text")
                    if isinstance(csv_text, str) and csv_text:
                        content_blocks.append({"type": "text", "text": csv_text})
                elif ptype == "input_image":
                    image_url = part.get("image_url")
                    url = image_url.get("url") if isinstance(image_url, dict) else image_url
                    already_redacted = bool(part.get("_pryv_image_redacted"))
                    media_type = None
                    b64 = None
                    if isinstance(url, str) and url.startswith("data:"):
                        b64, media_type = data_url_to_base64(url)
                        if b64 and media_type and not already_redacted:
                            b64 = redact_base64_image(b64)
                            media_type = image_media_type(b64)
                    elif isinstance(url, str) and url.startswith("https://"):
                        b64, media_type = fetch_image_to_base64(url)
                        if not b64 or not media_type:
                            raise RuntimeError("Failed to fetch remote image securely")
                        if not already_redacted:
                            b64 = redact_base64_image(b64)
                            media_type = image_media_type(b64)
                    if b64 and media_type:
                        content_blocks.append({
                            "type": "image",
                            "source": {"type": "base64", "media_type": media_type, "data": b64},
                        })
                elif ptype == "input_pdf":
                    # Inline PDF for Anthropic => map to document block with base64
                    b64 = part.get("base64")
                    if isinstance(b64, str) and b64:
                        content_blocks.append({
                            "type": "document",
                            "source": {"type": "base64", "media_type": "application/pdf", "data": b64},
                        })
                        appended_pdfs += 1
            try:
                dbg("anthropic_pdf_blocks", {"count": appended_pdfs})
            except Exception:
                pass
        else:
            # text only
            final_text = f"{context}\n\n{clean_prompt}" if context else clean_prompt  # type: ignore[str-bytes-safe]
            content_blocks.append({"type": "text", "text": final_text})

        # Enable web search tool if requested by the caller
        tools_param = None
        try:
            if tools and models[model_id].get("supports_web_search"):
                for t in tools:
                    if (isinstance(t, dict) and t.get("type") == "web_search") or (isinstance(t, str) and t == "web_search"):
                        tools_param = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]
                        break
        except Exception:
            tools_param = None

        ai = _get_anthropic_client(api_key=model["api_key"])  # type: ignore[arg-type]
        thinking_kwargs = _anthropic_thinking_kwargs(reasoning)
        # True streaming with Anthropic
        stream_kwargs: dict[str, object] = {
            "model": model["id"],
            "max_tokens": _anthropic_max_tokens(reasoning),
            "system": system_prompt(tools),
            "messages": [{"role": "user", "content": content_blocks}],
        }
        if thinking_kwargs:
            stream_kwargs.update(thinking_kwargs)
        # Only include tools when it is a non-empty list; Anthropic rejects tools: null/None
        if isinstance(tools_param, list) and tools_param:
            stream_kwargs["tools"] = tools_param

        with ai.messages.stream(**stream_kwargs) as stream:
            saw_text = False
            # Stream textual deltas as they arrive
            for delta in stream.text_stream:
                if not isinstance(delta, str) or not delta:
                    continue
                saw_text = True
                buffer += delta
                if not ttft_logged and delta:
                    ttft_ms = int((time.time() - stream_start_ts) * 1000)
                    dbg("TTFT (Anthropic)", f"{ttft_ms}ms")
                    ttft_logged = True
                buffer, words = _maybe_flush_buffer(buffer)
                if words:
                    yield words

            if not saw_text and not buffer:
                fallback_text = _extract_anthropic_final_text(stream)
                if fallback_text:
                    buffer += fallback_text
                    try:
                        dbg(
                            "anthropic_stream_final_text_fallback",
                            {"model_id": model["id"], "chars": len(fallback_text)},
                        )
                    except Exception:
                        pass
                else:
                    # Claude's safety checks refuse with HTTP 200 and no text, and thinking can use up
                    # max_tokens. An empty answer would look like a complete one.
                    raise RuntimeError(f"Claude ended without an answer: {_anthropic_stop_reason(stream)}")

    elif model["provider"] == "google":
        # Google Gemini (REST) via SSE streaming with multimodal support
        is_multimodal_gemini = isinstance(clean_prompt, list)
        
        try:
            dbg("gemini_build_request_start", {
                "model": model.get("id"),
                "has_context": bool(context),
                "has_tools": bool(tools),
                "has_urls": bool(urls),
                "is_multimodal": is_multimodal_gemini,
                "request_id": request_id
            })
        except Exception:
            pass

        # Build parts array for Gemini API
        parts: list[dict] = []
        
        if is_multimodal_gemini:
            # Process multimodal content (text + images + PDFs + CSVs)
            from utils import redact_base64_image
            image_count = 0
            pdf_count = 0
            text_parts = []
            
            for part in clean_prompt:  # type: ignore[assignment]
                if not isinstance(part, dict):
                    continue
                
                ptype = part.get("type")
                
                if ptype == "input_text":
                    text_content = part.get("text", "")
                    if text_content:
                        text_parts.append(text_content)
                
                elif ptype == "input_image":
                    # Convert to Gemini inline_data format
                    image_url = part.get("image_url")
                    url = image_url.get("url") if isinstance(image_url, dict) else image_url
                    already_redacted = bool(part.get("_pryv_image_redacted"))
                    
                    if isinstance(url, str) and url:
                        if url.startswith("data:"):
                            b64, media_type = data_url_to_base64(url)
                            if b64 and media_type:
                                if not already_redacted:
                                    b64 = redact_base64_image(b64)
                                    media_type = image_media_type(b64)
                                parts.append({
                                    "inline_data": {
                                        "mime_type": media_type,
                                        "data": b64
                                    }
                                })
                                image_count += 1
                        elif url.startswith("https://"):
                            b64, media_type = fetch_image_to_base64(url)
                            if not b64 or not media_type:
                                raise RuntimeError("Failed to fetch remote image securely")
                            if not already_redacted:
                                b64 = redact_base64_image(b64)
                                media_type = image_media_type(b64)
                            parts.append({
                                "inline_data": {
                                    "mime_type": media_type,
                                    "data": b64
                                }
                            })
                            image_count += 1
                
                elif ptype == "input_pdf":
                    # Inline PDF for Gemini => map to inline_data with application/pdf
                    b64 = part.get("base64")
                    if isinstance(b64, str) and b64:
                        parts.append({
                            "inline_data": {
                                "mime_type": "application/pdf",
                                "data": b64
                            }
                        })
                        pdf_count += 1
                        try:
                            dbg("gemini_pdf_added", {"base64_length": len(b64)})
                        except Exception:
                            pass

                elif ptype == "input_csv":
                    csv_text = part.get("text")
                    if isinstance(csv_text, str) and csv_text:
                        csv_b64 = base64.b64encode(csv_text.encode("utf-8")).decode("ascii")
                        parts.append({
                            "inline_data": {
                                "mime_type": "text/csv",
                                "data": csv_b64,
                            }
                        })
            
            # Prepend context and text parts as a single text part
            final_text_parts = []
            if context:
                final_text_parts.append(context)
            final_text_parts.extend(text_parts)
            
            if final_text_parts:
                combined_text = "\n\n".join(final_text_parts)
                # Append URL list to guide the UrlContext tool
                try:
                    if isinstance(urls, list) and urls:
                        safe_urls = [u for u in urls if isinstance(u, str) and u.startswith("http")]
                        if safe_urls:
                            joined = ", ".join(safe_urls[:20])
                            combined_text += f"\n\nAlso consider these URLs: {joined}"
                except Exception:
                    pass
                # Insert text at the beginning
                parts.insert(0, {"text": combined_text})
            
            try:
                dbg("gemini_multimodal_built", {
                    "total_parts": len(parts),
                    "images": image_count,
                    "pdfs": pdf_count,
                    "has_text": len(final_text_parts) > 0
                })
            except Exception:
                pass
        else:
            # Text-only mode
            try:
                final_text = f"{context}\n\n{clean_prompt}" if (context and isinstance(clean_prompt, str)) else (clean_prompt if isinstance(clean_prompt, str) else "")
            except Exception:
                final_text = clean_prompt if isinstance(clean_prompt, str) else ""

            # Append URL list to guide the UrlContext tool
            try:
                if isinstance(urls, list) and urls:
                    safe_urls = [u for u in urls if isinstance(u, str) and u.startswith("http")]
                    if safe_urls:
                        joined = ", ".join(safe_urls[:20])
                        suffix = f"\n\nAlso consider these URLs: {joined}"
                        final_text = (final_text or "") + suffix
            except Exception:
                pass
            
            parts = [{"text": final_text or ""}]

        body: dict[str, object] = {
            # Overrides the project's logging setting, which keeps prompts and answers for up to
            # 55 days and is on by default in projects created since 26 October 2026.
            "store": False,
            "systemInstruction": {
                "parts": [{"text": system_prompt(tools)}],
            },
            "contents": [
                {
                    "role": "user",
                    "parts": parts,
                }
            ],
        }
        thinking_cfg = _gemini_thinking_config(model_id, reasoning)
        if thinking_cfg is not None:
            body["generationConfig"] = {"thinkingConfig": thinking_cfg}

        # Tools mapping: web_search => google_search; urls present => urlContext
        tools_payload = _gemini_tools_payload(model_id, tools, urls if isinstance(urls, list) else None)
        if tools_payload:
            body["tools"] = tools_payload

        # SSE endpoint (API key sent via x-goog-api-key header, never URL query param)
        base_url = model["base_url"]
        sse_url = f"{base_url}/v1beta/models/{model['id']}:streamGenerateContent?alt=sse"

        total_text = ""
        gm: dict | None = None
        url_meta: dict | None = None
        usage_meta: dict | None = None
        sse_lines = 0
        delta_events = 0

        headers = {
            "Accept": "text/event-stream",
            "x-goog-api-key": model.get("api_key") or "",
        }
        try:
            dbg("gemini_stream_begin", {"model": model.get("id"), "tools": bool(tools_payload), "urls": (len(urls) if isinstance(urls, list) else 0), "request_id": request_id})
        except Exception:
            pass
        try:
            # Nothing arrives while Gemini thinks, so wait for the first bytes as long as for the others.
            timeout = httpx.Timeout(60.0, read=600.0)
            with ai_httpx.stream("POST", sse_url, json=body, headers=headers, timeout=timeout) as resp:
                try:
                    resp.raise_for_status()
                except Exception as e:
                    try:
                        dbg("gemini_stream_http_error", {"status": getattr(resp, "status_code", None), "text": getattr(resp, "text", "")[:512]})
                    except Exception:
                        pass
                    raise e
                # Proper SSE parsing: accumulate events until double newline (LF or CRLF)
                event_buffer = b""
                chunk_count = 0
                for raw_chunk in resp.iter_bytes():
                    chunk_count += 1
                    if not raw_chunk:
                        continue
                    event_buffer += raw_chunk.replace(b"\r\n", b"\n")
                    try:
                        if chunk_count == 1:
                            dbg("gemini_first_chunk", {"size": len(raw_chunk), "preview": raw_chunk[:100]})
                    except Exception:
                        pass
                    
                    # SSE events are delimited by double newlines
                    while b"\n\n" in event_buffer:
                        event, event_buffer = event_buffer.split(b"\n\n", 1)
                        try:
                            event_str = event.decode("utf-8")
                        except Exception:
                            continue
                        
                        # Extract all data: lines from the event
                        # Each data: line contains its own complete JSON object
                        for line in event_str.split("\n"):
                            line = line.strip()
                            if not line.startswith("data:"):
                                continue
                            
                            data_str = line[5:].strip()
                            if not data_str or data_str == "[DONE]":
                                continue
                            
                            sse_lines += 1
                            try:
                                chunk = json.loads(data_str)
                            except Exception:
                                try:
                                    dbg("gemini_stream_json_parse_error", data_str[:256])
                                except Exception:
                                    pass
                                continue

                            # Extract incremental text (ignore thought parts)
                            try:
                                cand = (chunk.get("candidates") or [None])[0] or {}
                                # usage
                                usage_meta = chunk.get("usageMetadata") or usage_meta
                                # grounding metadata
                                gm = cand.get("groundingMetadata") or cand.get("grounding_metadata") or gm
                                url_meta = cand.get("url_context_metadata") or chunk.get("url_context_metadata") or url_meta
                                content = cand.get("content") or {}
                                parts = content.get("parts") or []
                                agg = "".join(
                                    [
                                        p.get("text", "")
                                        for p in parts
                                        if isinstance(p, dict)
                                        and not p.get("thought")
                                        and isinstance(p.get("text"), str)
                                    ]
                                )
                                if agg:
                                    delta_text = agg[len(total_text):] if agg.startswith(total_text) else agg
                                    total_text = agg if len(agg) >= len(total_text) else total_text
                                    if delta_text:
                                        delta_events += 1
                                        buffer += delta_text
                                        if not ttft_logged and delta_text:
                                            ttft_ms = int((time.time() - stream_start_ts) * 1000)
                                            dbg("TTFT (Gemini)", f"{ttft_ms}ms")
                                            ttft_logged = True
                                        buffer, words = _maybe_flush_buffer(buffer)
                                        if words:
                                            yield words
                            except Exception as e:
                                try:
                                    dbg("gemini_stream_chunk_error", str(e))
                                except Exception:
                                    pass
                                continue
                
                # Process any remaining data in the buffer (last event may not have trailing \n\n)
                if event_buffer:
                    try:
                        # Split remaining buffer by \n\n to get individual SSE events
                        events = event_buffer.replace(b"\r\n", b"\n").split(b"\n\n")
                        for event in events:
                            if not event:
                                continue
                            try:
                                event_str = event.decode("utf-8")
                            except Exception:
                                continue
                            
                            # Extract all data: lines from the event
                            # Each data: line contains its own complete JSON object
                            for line in event_str.split("\n"):
                                line = line.strip()
                                if not line.startswith("data:"):
                                    continue
                                
                                data_str = line[5:].strip()
                                if not data_str or data_str == "[DONE]":
                                    continue
                                
                                sse_lines += 1
                                try:
                                    chunk = json.loads(data_str)
                                    # Extract incremental text (ignore thought parts)
                                    cand = (chunk.get("candidates") or [None])[0] or {}
                                    usage_meta = chunk.get("usageMetadata") or usage_meta
                                    gm = cand.get("groundingMetadata") or cand.get("grounding_metadata") or gm
                                    url_meta = cand.get("url_context_metadata") or chunk.get("url_context_metadata") or url_meta
                                    content = cand.get("content") or {}
                                    parts = content.get("parts") or []
                                    agg = "".join(
                                        [
                                            p.get("text", "")
                                            for p in parts
                                            if isinstance(p, dict)
                                            and not p.get("thought")
                                            and isinstance(p.get("text"), str)
                                        ]
                                    )
                                    if agg:
                                        delta_text = agg[len(total_text):] if agg.startswith(total_text) else agg
                                        total_text = agg if len(agg) >= len(total_text) else total_text
                                        if delta_text:
                                            delta_events += 1
                                            buffer += delta_text
                                            if not ttft_logged and delta_text:
                                                ttft_ms = int((time.time() - stream_start_ts) * 1000)
                                                dbg("TTFT (Gemini)", f"{ttft_ms}ms")
                                                ttft_logged = True
                                            buffer, words = _maybe_flush_buffer(buffer)
                                            if words:
                                                yield words
                                except Exception as e:
                                    try:
                                        dbg("gemini_final_buffer_parse_error", {"error": str(e), "data_preview": data_str[:200] if isinstance(data_str, str) else str(data_str)[:200]})
                                    except Exception:
                                        pass
                    except Exception:
                        pass
                
                try:
                    dbg("gemini_loop_complete", {"total_chunks": chunk_count, "final_buffer_size": len(event_buffer), "processed_buffer": event_buffer is not None and len(event_buffer) > 0})
                except Exception:
                    pass
        except Exception as e:
            try:
                dbg("gemini_stream_exception", str(e))
            except Exception:
                pass
            raise e
        try:
            dbg("gemini_stream_end", {"sse_lines": sse_lines, "delta_events": delta_events, "total_text_len": len(total_text), "has_grounding": bool(gm), "has_url_meta": bool(url_meta), "has_usage": bool(usage_meta), "request_id": request_id, "total_chunks": chunk_count})
        except Exception:
            pass

        # Save metadata for follow-up fetch by requestId
        try:
            if request_id and (gm or url_meta or usage_meta):
                data: dict = {}
                if gm:
                    data["groundingMetadata"] = gm
                    try:
                        if isinstance(gm, dict) and gm.get("webSearchQueries"):
                            data["webSearchQueries"] = gm.get("webSearchQueries")
                    except Exception:
                        pass
                if url_meta:
                    data["urlContextMetadata"] = url_meta
                if usage_meta:
                    data["usageMetadata"] = usage_meta
                set_gemini_metadata(request_id, data, owner_user_id=owner_user_id)
        except Exception as e:
            try:
                dbg("gemini_metadata_store_error", str(e))
            except Exception:
                pass

    else:
        # xAI using Responses API
        ai = _get_openai_client(
            api_key=model["api_key"],
            base_url=model["base_url"],
        )
        # Build the input messages
        msgs: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": system_prompt(tools)},
        ]
        if context:
            msgs.append({"role": "assistant", "content": context})
        
        if is_multimodal and isinstance(clean_prompt, list):
            # Convert input_pdf parts to JPEG images for xAI (xAI doesn't support native PDF)
            xai_content = []
            pdf_count = 0
            try:
                for part in clean_prompt:  # type: ignore[assignment]
                    if not isinstance(part, dict):
                        xai_content.append(part)
                        continue
                    ptype = part.get("type")
                    if ptype == "input_pdf":
                        # Convert PDF to JPEG images, one per page: all of them, or the request fails
                        b64 = part.get("base64")
                        if isinstance(b64, str) and b64:
                            jpeg_images_b64 = _pdf_pages_for_xai(b64)
                            # Append each page as a picture
                            for img_b64 in jpeg_images_b64:
                                # Validate and compress if needed for xAI's 20 MiB limit
                                validated_b64 = validate_and_compress_image_for_xai(img_b64)
                                xai_content.append(_xai_image_part(f"data:image/jpeg;base64,{validated_b64}"))
                            pdf_count += 1
                            dbg("xai_pdf_to_images", {"pages_converted": len(jpeg_images_b64)})
                    elif ptype == "input_image":
                        # Keep the picture within xAI's limits
                        image_url = part.get("image_url")
                        url = image_url.get("url") if isinstance(image_url, dict) else image_url
                        if isinstance(url, str) and url:
                            # Extract base64 from data URL if present
                            validated_url = url
                            if url.startswith("data:"):
                                try:
                                    b64, _ = data_url_to_base64(url)
                                    if b64:
                                        # Validate and compress if needed for xAI's 20 MiB limit
                                        validated_b64 = validate_and_compress_image_for_xai(b64)
                                        validated_url = f"data:{image_media_type(validated_b64)};base64,{validated_b64}"
                                except Exception:
                                    pass  # Use original URL on error
                            xai_content.append(_xai_image_part(validated_url))
                    elif ptype == "input_text":
                        text_content = part.get("text", "")
                        if text_content:
                            xai_content.append({"type": "input_text", "text": text_content})
                    elif ptype == "input_csv":
                        csv_text = part.get("text")
                        if isinstance(csv_text, str) and csv_text:
                            xai_content.append({"type": "input_text", "text": csv_text})
                    else:
                        xai_content.append(_strip_internal_keys_from_part(part))
                if pdf_count > 0:
                    dbg("xai_pdf_conversion", {"count": pdf_count})
            except Exception as e:
                dbg("xai_pdf_conversion_error", str(e))
                raise  # an answer without the document would look complete
            
            msgs.append({"role": "user", "content": xai_content})  # type: ignore[arg-type]
        else:
            # Text-only message
            user_text = f"{clean_prompt}" if isinstance(clean_prompt, str) else ""
            msgs.append({"role": "user", "content": user_text})
        
        # Log compact request metrics before API call (no redundant full JSON dump)
        try:
            msg_details = []
            total_content_size = 0
            for idx, msg in enumerate(msgs):
                role = msg.get("role", "unknown")
                content = msg.get("content", "")
                content_info = {}
                
                if isinstance(content, str):
                    content_info = {"type": "text", "length": len(content)}
                    total_content_size += len(content)
                elif isinstance(content, list):
                    parts_info = []
                    for part in content:
                        if isinstance(part, dict):
                            ptype = part.get("type", "unknown")
                            if ptype == "input_image":
                                url = str(part.get("image_url", ""))
                                url_len = len(url)
                                total_content_size += url_len
                                url_preview = url[:100] + "..." if len(url) > 100 else url
                                parts_info.append({"type": ptype, "url_length": url_len, "url_preview": url_preview, "detail": part.get("detail")})
                            elif ptype == "input_text":
                                text_len = len(part.get("text", ""))
                                total_content_size += text_len
                                parts_info.append({"type": ptype, "length": text_len})
                            else:
                                part_str = str(part)
                                total_content_size += len(part_str)
                                parts_info.append({"type": ptype, "length": len(part_str)})
                    content_info = {"type": "array", "parts": len(content), "parts_detail": parts_info}
                
                msg_details.append({"index": idx, "role": role, "content": content_info})
            
            dbg("xai_request_details", {
                "model": model["id"],
                "total_messages": len(msgs),
                "message_details": msg_details,
                "total_content_size_bytes": total_content_size,
                "total_content_size_mb": round(total_content_size / (1024 * 1024), 2),
            })
        except Exception as log_err:
            dbg("xai_request_logging_error", str(log_err))
        
        # Use Responses API for xAI (grok) with search tools enabled when requested
        stream_kwargs: dict[str, object] = {
            "model": model["id"],
            "input": msgs,
            **_XAI_PRIVACY,
        }
        if reasoning:
            stream_kwargs["reasoning"] = reasoning
        tools_payload = None
        try:
            tools_payload = _grok_search_tools(tools)
            if tools_payload:
                stream_kwargs["tools"] = tools_payload
        except Exception:
            tools_payload = None

        try:
            dbg("xai_responses_stream_begin", {
                "model": model["id"],
                "has_tools": bool(tools_payload),
                "request_id": request_id,
            })
        except Exception:
            pass

        with ai.responses.stream(**stream_kwargs) as stream:
            saw_text = False
            fallback_text = ""
            unhandled_event_types: set[str] = set()
            for event in stream:
                evt_type = getattr(event, "type", None)
                if evt_type in ("response.error", "error"):
                    raise RuntimeError(getattr(event, "error", "xAI Responses stream error"))
                if evt_type in ("response.completed", "response.incomplete"):
                    _note_answer_cost(request_id, model_id, event)

                delta_text = ""
                if evt_type in _ALLOWED_TEXT_DELTA_EVENT_TYPES:
                    delta_text = (
                        getattr(event, "delta", "")
                        or getattr(event, "output_text", "")
                        or _extract_event_text(event)
                    )
                else:
                    if evt_type in ("response.completed", "response.output_text.done", "response.content_part.done"):
                        candidate_text = _extract_event_text(event)
                        if candidate_text and len(candidate_text) > len(fallback_text):
                            fallback_text = candidate_text
                    if isinstance(evt_type, str):
                        unhandled_event_types.add(evt_type)

                if delta_text:
                    saw_text = True
                    buffer += delta_text

                    if not ttft_logged and delta_text:
                        ttft_ms = int((time.time() - stream_start_ts) * 1000)
                        dbg("TTFT (Responses - xAI)", f"{ttft_ms}ms")
                        ttft_logged = True

                    buffer, words = _maybe_flush_buffer(buffer)
                    if words:
                        yield words
            try:
                stream.until_done()
            except Exception:
                pass

            if not saw_text and not buffer:
                final_text = _extract_responses_stream_final_text(stream)
                if final_text and len(final_text) > len(fallback_text):
                    fallback_text = final_text

            if not saw_text and not buffer and fallback_text:
                buffer += fallback_text
                try:
                    dbg(
                        "responses_stream_final_text_fallback",
                        {"provider": model["provider"], "model_id": model["id"], "chars": len(fallback_text)},
                    )
                except Exception:
                    pass
            elif not saw_text and unhandled_event_types:
                try:
                    dbg(
                        "responses_stream_unhandled_events",
                        {
                            "provider": model["provider"],
                            "model_id": model["id"],
                            "event_types": sorted(unhandled_event_types),
                        },
                    )
                except Exception:
                    pass

    # Consume last of buffer
    buffer, words = _maybe_flush_buffer(buffer, force=True)
    if words:
        yield words
    if buffer:
        words = buffer.split(" ")
        yield words


def get_ai_response(
    model_id: ModelId,
    messages: Iterable[ChatCompletionMessageParam],
    tools: list[dict] | None = None,
    reasoning: ReasoningConfig | None = None,
):
    assert_inference_allowed()
    if _on_sandbox_host():
        return SANDBOX_ANSWER
    model_id = normalize_model_id(model_id)  # type: ignore[assignment]
    model = models[model_id]
    response_text = ""
    messages = [
        {**message, "content": _without_attachment_names(message.get("content"))}
        if isinstance(message, dict)
        else message
        for message in messages
    ]

    # Prefer Responses API for OpenAI provider; x.ai also uses Responses API for grok
    if model["provider"] == "openai":
        ai = _get_openai_client(
            api_key=model["api_key"],
            base_url=model["base_url"],
        )
        # Convert to string input + instructions when all contents are plain text
        msgs = list(messages)
        can_flatten = True
        system_text = None
        context_text = None
        user_chunks: list[str] = []
        for m in msgs:
            role = m.get("role")  # type: ignore[assignment]
            content = m.get("content")  # type: ignore[assignment]
            if isinstance(content, str):
                if role == "system":
                    system_text = content
                elif role == "assistant":
                    context_text = content
                elif role == "user":
                    user_chunks.append(content)
                else:
                    user_chunks.append(content)
            else:
                can_flatten = False
                break

        if can_flatten and user_chunks:
            combined_user = "\n\n".join(user_chunks)
            final_input = f"{context_text}\n\n{combined_user}" if context_text else combined_user
            create_kwargs = {
                "model": model["id"],
                "input": final_input,
                "store": False,
            }
            if system_text:
                create_kwargs["instructions"] = system_text
        else:
            # Fallback: forward messages array directly (e.g., multimodal parts)
            # Convert input_pdf to input_file for any multimodal content
            converted_msgs = []
            try:
                pdf_index = 0
                for msg in msgs:
                    if not isinstance(msg, dict):
                        converted_msgs.append(msg)
                        continue
                    content = msg.get("content")
                    if isinstance(content, list):
                        # Convert PDF parts in content array
                        converted_content = []
                        for part in content:
                            if isinstance(part, dict) and part.get("type") == "input_pdf":
                                b64 = part.get("base64")
                                if isinstance(b64, str) and b64:
                                    data_url = f"data:application/pdf;base64,{b64}"
                                    pdf_index += 1
                                    file_part = {
                                        "type": "input_file",
                                        "file_data": data_url,
                                        "filename": _provider_pdf_filename(pdf_index),
                                    }
                                    converted_content.append(file_part)
                                else:
                                    converted_content.append(part)
                            elif isinstance(part, dict) and part.get("type") == "input_csv":
                                converted_content.append({"type": "input_text", "text": part.get("text") or ""})
                            else:
                                converted_content.append(_strip_internal_keys_from_part(part))
                        converted_msgs.append({**msg, "content": converted_content})
                    else:
                        converted_msgs.append(msg)
            except Exception:
                converted_msgs = msgs
            
            create_kwargs = {
                "model": model["id"],
                "input": converted_msgs,
                "store": False,
            }
        try:
            if tools and models[model_id].get("supports_web_search"):
                create_kwargs["tools"] = tools
        except Exception:
            pass
        if model_id in GPT_REASONING_MODEL_IDS and reasoning:
            create_kwargs["reasoning"] = reasoning

        create_started_at = time.time()
        _log_openai_responses_start(
            "create",
            model_id=model_id,
            request_id=None,
            reasoning=reasoning,
            input_payload=create_kwargs.get("input"),
            tools=create_kwargs.get("tools"),
        )
        try:
            response = ai.responses.create(**create_kwargs)
        except Exception as e:
            _log_openai_responses_error(
                "create",
                model_id=model_id,
                request_id=None,
                reasoning=reasoning,
                error=e,
            )
            raise
        response_text = _extract_openai_response_text(response)
        _log_openai_responses_complete(
            "create",
            model_id=model_id,
            request_id=None,
            reasoning=reasoning,
            elapsed_ms=int((time.time() - create_started_at) * 1000),
            output_chars=len(response_text),
            delta_events=0,
            fallback_used=False,
            response=response,
        )
    elif model["provider"] == "xai":
        ai = _get_openai_client(
            api_key=model["api_key"],
            base_url=model["base_url"],
        )
        # xAI Responses API with search tools (grok)
        converted_msgs = []
        try:
            for msg in list(messages):
                if not isinstance(msg, dict):
                    converted_msgs.append(msg)
                    continue
                content = msg.get("content")
                if isinstance(content, list):
                    # Convert PDF parts in content array
                    converted_content = []
                    for part in content:
                        if isinstance(part, dict) and part.get("type") == "input_pdf":
                            b64 = part.get("base64")
                            if isinstance(b64, str) and b64:
                                jpeg_images_b64 = _pdf_pages_for_xai(b64)
                                # Append each page as a picture
                                for img_b64 in jpeg_images_b64:
                                    validated_b64 = validate_and_compress_image_for_xai(img_b64)
                                    converted_content.append(_xai_image_part(f"data:image/jpeg;base64,{validated_b64}"))
                                dbg("xai_pdf_to_images_nonstream", {"pages_converted": len(jpeg_images_b64)})
                            else:
                                converted_content.append(_strip_internal_keys_from_part(part))
                        elif isinstance(part, dict) and part.get("type") == "input_image":
                            # Keep the picture within xAI's limits
                            image_url = part.get("image_url")
                            url = image_url.get("url") if isinstance(image_url, dict) else image_url
                            if isinstance(url, str) and url:
                                validated_url = url
                                if url.startswith("data:"):
                                    try:
                                        b64, _ = data_url_to_base64(url)
                                        if b64:
                                            validated_b64 = validate_and_compress_image_for_xai(b64)
                                            validated_url = f"data:{image_media_type(validated_b64)};base64,{validated_b64}"
                                    except Exception:
                                        pass
                                converted_content.append(_xai_image_part(validated_url))
                        elif isinstance(part, dict) and part.get("type") == "input_text":
                            text_content = part.get("text", "")
                            if text_content:
                                converted_content.append({"type": "input_text", "text": text_content})
                        elif isinstance(part, dict) and part.get("type") == "input_csv":
                            csv_text = part.get("text")
                            if isinstance(csv_text, str) and csv_text:
                                converted_content.append({"type": "input_text", "text": csv_text})
                        else:
                            converted_content.append(_strip_internal_keys_from_part(part))
                    converted_msgs.append({**msg, "content": converted_content})
                else:
                    converted_msgs.append(msg)
        except Exception as e:
            dbg("xai_pdf_conversion_error_nonstream", str(e))
            raise  # an answer without the document would look complete

        # Ensure system prompt + context are present (match streaming path)
        msgs = [{"role": "system", "content": system_prompt(tools)}]
        for m in converted_msgs:
            if not isinstance(m, dict):
                continue
            role = m.get("role")
            if role == "assistant":
                msgs.append(m)
            elif role == "system":
                # Keep most recent system message as context
                msgs[0] = m
            else:
                msgs.append(m)

        create_kwargs: dict[str, object] = {
            "model": model["id"],
            "input": msgs,
            **_XAI_PRIVACY,
        }
        if reasoning:
            create_kwargs["reasoning"] = reasoning
        tools_payload = None
        try:
            tools_payload = _grok_search_tools(tools)
            if tools_payload:
                create_kwargs["tools"] = tools_payload
        except Exception:
            tools_payload = None

        response = ai.responses.create(**create_kwargs)
        response_text = getattr(response, "output_text", None) or ""
        if not response_text:
            try:
                for item in getattr(response, "output", []) or []:
                    if getattr(item, "type", None) == "message":
                        for content in getattr(item, "content", []) or []:
                            if getattr(content, "type", None) == "output_text":
                                response_text = getattr(content, "text", "")
                                if response_text:
                                    break
                        if response_text:
                            break
            except Exception:
                pass
    elif model["provider"] == "google":
        # Google Gemini non-streaming via REST generateContent
        try:
            # Flatten messages to a single user turn with separate systemInstruction
            system_text = None
            context_text = None
            user_chunks: list[str] = []
            for m in messages:
                role = m.get("role")
                content = m.get("content")
                if isinstance(content, str):
                    if role == "system":
                        system_text = content
                    elif role == "assistant":
                        context_text = content
                    elif role == "user":
                        user_chunks.append(content)
                    else:
                        user_chunks.append(content)
            final_input = "\n\n".join([t for t in [(context_text or None), ("\n\n".join(user_chunks) if user_chunks else None)] if t])
        except Exception:
            system_text = None
            final_input = ""

        base_url = model["base_url"]
        url = f"{base_url}/v1beta/models/{model['id']}:generateContent"
        headers = {
            "x-goog-api-key": model.get("api_key") or "",
        }
        body: dict[str, object] = {
            "store": False,  # as in stream_ai_response
            "systemInstruction": {
                "parts": [{"text": system_text or system_prompt(tools)}],
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": final_input}],
                }
            ],
        }
        thinking_cfg = _gemini_thinking_config(model_id, reasoning)
        if thinking_cfg is not None:
            body["generationConfig"] = {"thinkingConfig": thinking_cfg}
        tools_payload = _gemini_tools_payload(model_id, tools)
        if tools_payload:
            body["tools"] = tools_payload
        try:
            dbg("gemini_nonstream_begin", {"model": model.get("id"), "body_chars": len(final_input)})
        except Exception:
            pass
        try:
            res = ai_httpx.post(url, json=body, headers=headers, timeout=60.0)
            res.raise_for_status()
            data = res.json()
            cand = (data.get("candidates") or [None])[0] or {}
            content = cand.get("content") or {}
            parts = content.get("parts") or []
            response_text = "".join(
                [
                    p.get("text", "")
                    for p in parts
                    if isinstance(p, dict)
                    and not p.get("thought")
                    and isinstance(p.get("text"), str)
                ]
            )
            try:
                dbg("gemini_nonstream_end", {"status": res.status_code, "text_len": len(response_text)})
            except Exception:
                pass
        except Exception:
            response_text = ""
    elif model["provider"] == "anthropic":
        # Anthropic non-streaming (Messages API)
        from utils import redact_base64_image

        system_text = None
        content_blocks: list[dict] = []
        if isinstance(messages, list):
            context_text = None
            for m in messages:
                if not isinstance(m, dict):
                    continue
                if m.get("role") == "system" and isinstance(m.get("content"), str):
                    system_text = m.get("content")
                elif m.get("role") == "assistant" and isinstance(m.get("content"), str):
                    context_text = m.get("content")
            if context_text:
                content_blocks.append({"type": "text", "text": context_text})
        try:
            # Reuse streaming conversion semantics for multimodal input
            for m in messages:
                if not isinstance(m, dict):
                    continue
                if m.get("role") in ("system", "assistant"):
                    continue
                content = m.get("content")
                if isinstance(content, list):
                    for part in content:
                        if not isinstance(part, dict):
                            continue
                        ptype = part.get("type")
                        if ptype == "input_text":
                            text_content = part.get("text", "")
                            if text_content:
                                content_blocks.append({"type": "text", "text": text_content})
                        elif ptype == "input_csv":
                            csv_text = part.get("text")
                            if isinstance(csv_text, str) and csv_text:
                                content_blocks.append({"type": "text", "text": csv_text})
                        elif ptype == "input_image":
                            image_url = part.get("image_url")
                            url = image_url.get("url") if isinstance(image_url, dict) else image_url
                            already_redacted = bool(part.get("_pryv_image_redacted"))
                            b64 = None
                            media_type = None
                            if isinstance(url, str) and url.startswith("data:"):
                                b64, media_type = data_url_to_base64(url)
                                if b64 and media_type and not already_redacted:
                                    b64 = redact_base64_image(b64)
                                    media_type = image_media_type(b64)
                            elif isinstance(url, str) and url.startswith("https://"):
                                b64, media_type = fetch_image_to_base64(url)
                                if not b64 or not media_type:
                                    raise RuntimeError("Failed to fetch remote image securely")
                                if not already_redacted:
                                    b64 = redact_base64_image(b64)
                                    media_type = image_media_type(b64)
                            if b64 and media_type:
                                content_blocks.append({
                                    "type": "image",
                                    "source": {"type": "base64", "media_type": media_type, "data": b64},
                                })
                        elif ptype == "input_pdf":
                            b64 = part.get("base64")
                            if isinstance(b64, str) and b64:
                                content_blocks.append({
                                    "type": "document",
                                    "source": {"type": "base64", "media_type": "application/pdf", "data": b64},
                                })
                elif isinstance(content, str):
                    content_blocks.append({"type": "text", "text": content})
        except Exception as e:
            if isinstance(e, RuntimeError):
                raise
            content_blocks = [{"type": "text", "text": ""}]

        tools_param = None
        try:
            if tools and models[model_id].get("supports_web_search"):
                for t in tools:
                    if (isinstance(t, dict) and t.get("type") == "web_search") or (isinstance(t, str) and t == "web_search"):
                        tools_param = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]
                        break
        except Exception:
            tools_param = None

        ai = _get_anthropic_client(api_key=model["api_key"])  # type: ignore[arg-type]
        thinking_kwargs = _anthropic_thinking_kwargs(reasoning)
        create_kwargs_anthropic: dict[str, object] = {
            "model": model["id"],
            "max_tokens": 16_384,  # the SDK refuses more than 21,333 without streaming
            "system": system_text or system_prompt(tools),
            "messages": [{"role": "user", "content": content_blocks}],
        }
        if thinking_kwargs:
            create_kwargs_anthropic.update(thinking_kwargs)
        if isinstance(tools_param, list) and tools_param:
            create_kwargs_anthropic["tools"] = tools_param
        try:
            resp = ai.messages.create(**create_kwargs_anthropic)
            try:
                response_text = "".join(
                    [blk.text for blk in (resp.content or []) if getattr(blk, "type", "text") == "text" and getattr(blk, "text", None)]
                )
            except Exception:
                response_text = ""
        except Exception:
            response_text = ""

    return response_text


def count_tokens(text: str, model_id: ModelId):
    model_id = normalize_model_id(model_id)  # type: ignore[assignment]
    if model_id not in models:
        raise ValueError(f"No corresponding model found for model_id: {model_id}")
    model = models[model_id]

    # OpenAI and xAI tokens are counted locally using cached tiktoken encodings
    # (avoids blocking HTTP calls to /v1/tokenize-text on every turn/chunk).
    if model["provider"] in ("openai", "xai"):
        try:
            enc = _get_tiktoken_encoding(model_id if model["provider"] == "openai" else "o200k_base")
            if enc is not None:
                return len(enc.encode(text))
        except Exception:
            pass
        return max(1, int(len(text) / 4)) if text else 0

    # Anthropic: use heuristic for token estimation
    if model["provider"] == "anthropic":
        return max(1, int(len(text) / 4))

    # Google Gemini: heuristic if local tokenizer not available
    if model["provider"] == "google":
        return max(1, int(len(text) / 4))

    raise ValueError(f"No corresponding model found for model_id: {model_id}")


def calculate_price_for_text(
    text: str,
    type: Literal["input", "output"],
    model_id: ModelId,
    *,
    token_count: int | None = None,
    prompt_tokens: int = 0,
):
    """`prompt_tokens` is the input that an output answers: a long request costs more in both directions."""
    if type not in ("input", "output"):
        raise ValueError(f'Incorrect value given for "type": {type}')

    model_id = normalize_model_id(model_id)  # type: ignore[assignment]
    model = models[model_id]
    resolved_tokens = count_tokens(text, model_id) if token_count is None else max(0, int(token_count))
    # No more than CONTEXT_TOKEN_BUDGET is sent, whatever the caller holds.
    request_tokens = min(resolved_tokens if type == "input" else prompt_tokens, CONTEXT_TOKEN_BUDGET)
    long_context = model["long_context"]
    prices = long_context if long_context and request_tokens > long_context["over_tokens"] else model
    price = prices["input_price" if type == "input" else "output_price"]

    # Price is per 1M tokens
    total_price = resolved_tokens / 1_000_000 * price

    return total_price
