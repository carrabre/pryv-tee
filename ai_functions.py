from typing import Iterable, Literal
import json
import time

import tiktoken
from openai.types.chat import ChatCompletionMessageParam
from presidio_analyzer import AnalyzerEngine

from models import XAI_API_KEY, ModelId, models
from secure_openai_client import SecureHTTPXClient, create_secure_openai_client
from secure_anthropic_client import create_secure_anthropic_client
from utils import data_url_to_base64, fetch_image_to_base64, decode_base64_to_bytes, pdf_bytes_to_page_images_jpeg_b64
from utils import (
    SUMMARY_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    TITLE_SYSTEM_PROMPT,
    dbg,
    multireplace,
    swap_dict_keys_values,
    CONTEXT_TOKEN_BUDGET,
)

TITLE_MODEL_ID: ModelId = "grok-3"  # Restricted set
SUMMARY_MODEL_ID: ModelId = "gpt-5"  # Restricted set

# Set up the engine, loads the NLP module (spaCy model by default)
# and other PII recognizers
analyzer = AnalyzerEngine()


ai_httpx = SecureHTTPXClient(
    timeout=30.0,
    verify=True,  # Always verify SSL certificates
    follow_redirects=False,  # Don't follow redirects automatically
)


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
    
    # Use provided entities or fall back to comprehensive default list
    if entities is None:
        entities = [
            # fmt: off
            # Comprehensive entity list - ALL ENABLED by default
            # Frontend can override by passing custom entity list
            # ================================================================
            # Global
            "CREDIT_CARD",                   # Credit card numbers
            "CRYPTO",                        # Crypto wallet (Bitcoin)
            "DATE_TIME",                     # Dates and times ✅ ENABLED
            "EMAIL_ADDRESS",                 # Email addresses
            "IBAN_CODE",                     # International bank accounts
            "IP_ADDRESS",                    # IP addresses
            "NRP",                           # Nationality, religious, political
            "LOCATION",                      # Cities, countries, regions
            "PERSON",                        # Personal names ✅ ENABLED
            "PHONE_NUMBER",                  # Phone numbers
            "MEDICAL_LICENSE",               # Medical license numbers
            "URL",                           # Website URLs ✅ ENABLED
            # USA
            "US_BANK_NUMBER",                # US bank accounts
            "US_DRIVER_LICENSE",             # US driver licenses
            "US_ITIN",                       # US Taxpayer ID
            "US_PASSPORT",                   # US passports
            "US_SSN",                        # US Social Security
            "US_EIN",                        # US Employer ID ✅ ADDED
            # UK
            "UK_NHS",                        # UK health numbers
            "UK_NINO",                       # UK insurance numbers
            # Custom (from pii_recognizers.py)
            "ADDRESS",                       # Street addresses ✅ ADDED
            "CREDIT_CARD_LAST4",             # Card last 4 digits ✅ ADDED
            "RECEIPT_NUMBER",                # Invoice numbers ✅ ADDED
            "DATE",                          # Date patterns ✅ ADDED
            # fmt: on
        ]
    
    results = analyzer.analyze(
        text=prompt,
        entities=entities,
        language="en",
    )

    # Sort by score so that most credible get replaced first.
    results.sort(key=lambda result: result.score, reverse=True)

    # Count and link the same pieces of text to the same label,
    # for example, linking all instances of "Hagrid" to <PERSON_1>.
    text_replacements = {}
    entity_counts = {}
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

        text_replacements[sensitive_text] = new_label
        entity_counts[result.entity_type] = curr_count

    clean_prompt = multireplace(text=prompt, rep=text_replacements)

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


GEMINI_METADATA_CACHE: dict[str, dict] = {}


def set_gemini_metadata(request_id: str, data: dict):
    try:
        GEMINI_METADATA_CACHE[request_id] = {
            "created": int(time.time() * 1000),
            "data": data,
        }
        try:
            dbg("gemini_metadata_set", {"request_id": request_id, "keys": list(data.keys())})
        except Exception:
            pass
    except Exception:
        pass


def get_gemini_metadata(request_id: str) -> dict | None:
    try:
        item = GEMINI_METADATA_CACHE.get(request_id)
        if not item:
            return None
        # 10 min TTL
        if (int(time.time() * 1000) - int(item.get("created", 0))) > 10 * 60 * 1000:
            try:
                GEMINI_METADATA_CACHE.pop(request_id, None)
            except Exception:
                pass
            try:
                dbg("gemini_metadata_evicted", {"request_id": request_id})
            except Exception:
                pass
            return None
        return item.get("data")
    except Exception:
        return None


def stream_ai_response(
    clean_prompt: str | list,
    model_id: ModelId,
    context: str | None,
    tools: list[dict] | None = None,
    attachments: list[str] | None = None,
    urls: list[str] | None = None,
    request_id: str | None = None,
):
    model = models[model_id]

    # Use secure OpenAI client that implements network hardening playbook
    ai = create_secure_openai_client(
        api_key=model["api_key"],
        base_url=model["base_url"],
    )

    buffer = ""
    # Smaller buffer to flush words more frequently and avoid idle periods
    min_buffer_length_for_manip = 32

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

    # Prefer data: URLs for images by default (convert https:// to inline base64)
    try:
        if is_multimodal and isinstance(clean_prompt, list):
            from utils import redact_base64_image
            converted_parts = []
            for part in clean_prompt:  # type: ignore[assignment]
                if isinstance(part, dict) and part.get("type") == "input_image":
                    iu = part.get("image_url")
                    url = iu.get("url") if isinstance(iu, dict) else iu
                    if isinstance(url, str) and url.startswith("https://"):
                        try:
                            b64, media_type = fetch_image_to_base64(url)
                            if b64 and media_type:
                                # Redact PII from fetched image
                                b64 = redact_base64_image(b64)
                                data_url = f"data:{media_type};base64,{b64}"
                                detail = part.get("detail") or (iu.get("detail") if isinstance(iu, dict) else None) or "auto"
                                part = {"type": "input_image", "image_url": data_url, "detail": detail}
                        except Exception:
                            # If fetch/convert fails, keep original URL
                            pass
                converted_parts.append(part)
            clean_prompt = converted_parts  # type: ignore[assignment]
    except Exception:
        pass

    # Token-based trimming for context string
    if context:
        target_tokens = max(1, CONTEXT_TOKEN_BUDGET - 2000)
        try:
            if models[model_id]["provider"] == "openai":
                enc = tiktoken.encoding_for_model("gpt-4o" if model_id in ("gpt-5", "gpt-5-pro") else model_id)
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
        # Responses API streaming
        stream_kwargs = {
            "model": model["id"],
        }

        if is_multimodal:
            # Convert input_pdf parts to input_file format for OpenAI
            openai_content = []
            pdf_count = 0
            pdf_skipped = 0
            try:
                for part in clean_prompt:  # type: ignore[assignment]
                    if not isinstance(part, dict):
                        openai_content.append(part)
                        continue
                    ptype = part.get("type")
                    if ptype == "input_pdf":
                        # Convert to OpenAI input_file format with data URL
                        b64 = part.get("base64")
                        if isinstance(b64, str) and b64:
                            data_url = f"data:application/pdf;base64,{b64}"
                            file_part = {
                                "type": "input_file",
                                "file_data": data_url
                            }
                            file_name = part.get("file_name")
                            if file_name:
                                file_part["filename"] = file_name
                            else:
                                file_part["filename"] = "document.pdf"  # default fallback
                            openai_content.append(file_part)
                            pdf_count += 1
                        else:
                            # PDF part has invalid/empty base64 data - log and skip to prevent malformed content array
                            dbg("openai_pdf_skipped_invalid_base64", {"base64_type": type(b64).__name__, "is_empty": not b64})
                            pdf_skipped += 1
                    else:
                        openai_content.append(part)
                if pdf_count > 0:
                    dbg("openai_pdf_conversion", {"count": pdf_count})
                if pdf_skipped > 0:
                    dbg("openai_pdf_conversion_skipped", {"skipped": pdf_skipped})
                # Debug: log the structure of openai_content
                try:
                    content_summary = []
                    for i, item in enumerate(openai_content):
                        if isinstance(item, dict):
                            item_type = item.get("type", "unknown")
                            if item_type == "input_file":
                                file_len = len(item.get("file", ""))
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
                openai_content = clean_prompt  # type: ignore[assignment]
            
            # Build messages: system/context as plain strings, user content as parts
            msgs: list[ChatCompletionMessageParam] = [
                {"role": "system", "content": SYSTEM_PROMPT},
            ]
            if context:
                msgs.insert(1, {"role": "assistant", "content": context})
            msgs.append({"role": "user", "content": openai_content})  # type: ignore[arg-type]
            stream_kwargs["input"] = msgs
            
            # Enhanced debug logging: show exact request structure being sent to OpenAI
            try:
                # Log the user message content structure in detail
                user_msg = msgs[-1] if msgs else None
                if user_msg:
                    user_content = user_msg.get("content")
                    if isinstance(user_content, list):
                        content_detail = []
                        for idx, item in enumerate(user_content):
                            if isinstance(item, dict):
                                item_keys = list(item.keys())
                                item_types = {k: type(v).__name__ for k, v in item.items()}
                                # For file types, show first 100 chars of data URL
                                if item.get("type") == "input_file" and "file_url" in item:
                                    file_url = item["file_url"]
                                    preview = file_url[:100] + "..." if len(file_url) > 100 else file_url
                                    content_detail.append({
                                        "index": idx,
                                        "type": item.get("type"),
                                        "keys": item_keys,
                                        "value_types": item_types,
                                        "file_url_preview": preview
                                    })
                                else:
                                    content_detail.append({
                                        "index": idx,
                                        "type": item.get("type"),
                                        "keys": item_keys,
                                        "value_types": item_types
                                    })
                        dbg("openai_request_detail", {
                            "total_messages": len(msgs),
                            "user_content_type": "list",
                            "user_content_items": len(user_content),
                            "content_detail": content_detail
                        })
            except Exception as e:
                dbg("openai_request_logging_error", str(e))
        else:
            # Text-only: send simple string input and use instructions for system prompt
            final_input = f"{context}\n\n{clean_prompt}" if context else clean_prompt  # type: ignore[str-bytes-safe]
            stream_kwargs["input"] = final_input
            stream_kwargs["instructions"] = SYSTEM_PROMPT
        # Pass tools when supported and provided
        try:
            if tools and models[model_id].get("supports_web_search"):
                stream_kwargs["tools"] = tools
        except Exception:
            pass

        # Attach files when provided (OpenAI only)
        try:
            if isinstance(attachments, list) and attachments:
                att = [{"file_id": fid} for fid in attachments if isinstance(fid, str) and fid]
                dbg("openai_attachments", {"count": len(att)})
                stream_kwargs["attachments"] = att
        except Exception:
            pass

        with ai.responses.stream(**stream_kwargs) as stream:
            for event in stream:
                # The Responses API emits semantic events. We accumulate text deltas.
                evt_type = getattr(event, "type", None)
                if evt_type in ("response.output_text.delta", "output_text.delta", "response.delta", "message.delta"):
                    delta_text = getattr(event, "delta", "") or getattr(event, "output_text", "") or ""
                    buffer += delta_text

                    if not ttft_logged and delta_text:
                        ttft_ms = int((time.time() - stream_start_ts) * 1000)
                        dbg("TTFT (Responses)", f"{ttft_ms}ms")
                        ttft_logged = True

                    if len(buffer) >= min_buffer_length_for_manip:
                        words = buffer.split(" ")
                        last_word = words.pop() or ""
                        buffer = last_word
                        if words and any(w.strip() for w in words):
                            yield words
                elif evt_type in ("response.error", "error"):
                    # Bubble up errors gracefully by raising after loop ends
                    raise RuntimeError(getattr(event, "error", "stream error"))
                elif evt_type in ("response.completed", "completed"):
                    # Completion marker; we'll flush remaining buffer after loop
                    pass
            # Ensure we read to completion for responses.stream
            try:
                stream.until_done()
            except Exception:
                pass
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
                elif ptype == "input_image":
                    image_url = part.get("image_url")
                    url = image_url.get("url") if isinstance(image_url, dict) else image_url
                    media_type = None
                    b64 = None
                    if isinstance(url, str) and url.startswith("data:"):
                        b64, media_type = data_url_to_base64(url)
                        if b64 and media_type:
                            b64 = redact_base64_image(b64)
                    elif isinstance(url, str) and url.startswith("https://"):
                        b64, media_type = fetch_image_to_base64(url)
                        if b64 and media_type:
                            b64 = redact_base64_image(b64)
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

        ai = create_secure_anthropic_client(api_key=model["api_key"])  # type: ignore[arg-type]
        # True streaming with Anthropic
        stream_kwargs = {
            "model": model["id"],
            "max_tokens": 1024,
            "messages": [{"role": "user", "content": content_blocks}],
        }
        # Only include tools when it is a non-empty list; Anthropic rejects tools: null/None
        if isinstance(tools_param, list) and tools_param:
            stream_kwargs["tools"] = tools_param

        with ai.messages.stream(**stream_kwargs) as stream:
            # Stream textual deltas as they arrive
            for delta in stream.text_stream:
                buffer += delta
                if not ttft_logged and delta:
                    ttft_ms = int((time.time() - stream_start_ts) * 1000)
                    dbg("TTFT (Anthropic)", f"{ttft_ms}ms")
                    ttft_logged = True
                if len(buffer) >= min_buffer_length_for_manip:
                    words = buffer.split(" ")
                    last_word = words.pop() or ""
                    buffer = last_word
                    if words and any(w.strip() for w in words):
                        yield words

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
            # Process multimodal content (text + images + PDFs)
            from utils import redact_base64_image
            image_count = 0
            pdf_count = 0
            text_parts = []
            
            try:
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
                        
                        if isinstance(url, str) and url:
                            try:
                                # Extract base64 and media type from data URL
                                if url.startswith("data:"):
                                    b64, media_type = data_url_to_base64(url)
                                    if b64 and media_type:
                                        b64 = redact_base64_image(b64)
                                        parts.append({
                                            "inline_data": {
                                                "mime_type": media_type,
                                                "data": b64
                                            }
                                        })
                                        image_count += 1
                                elif url.startswith("https://"):
                                    # Fetch and convert HTTPS URLs
                                    b64, media_type = fetch_image_to_base64(url)
                                    if b64 and media_type:
                                        b64 = redact_base64_image(b64)
                                        parts.append({
                                            "inline_data": {
                                                "mime_type": media_type,
                                                "data": b64
                                            }
                                        })
                                        image_count += 1
                            except Exception as e:
                                try:
                                    dbg("gemini_image_conversion_error", {"error": str(e)})
                                except Exception:
                                    pass
                    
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
            except Exception as e:
                try:
                    dbg("gemini_multimodal_error", {"error": str(e)})
                except Exception:
                    pass
                # Fallback to empty text
                parts = [{"text": ""}]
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

        body = {
            "contents": [
                {
                    "role": "user",
                    "parts": parts,
                }
            ]
        }

        # Tools mapping: web_search => google_search; urls present => urlContext
        tools_payload: list[dict] = []
        try:
            if tools and models[model_id].get("supports_web_search"):
                for t in tools:
                    if (isinstance(t, dict) and t.get("type") == "web_search") or (isinstance(t, str) and t == "web_search"):
                        tools_payload.append({"google_search": {}})
                        break
        except Exception:
            pass
        try:
            if isinstance(urls, list) and urls:
                tools_payload.append({"urlContext": {}})
        except Exception:
            pass
        if tools_payload:
            body["tools"] = tools_payload

        # SSE endpoint
        base_url = model.get("base_url") or "https://generativelanguage.googleapis.com"
        sse_url = f"{base_url}/v1beta/models/{model['id']}:streamGenerateContent?alt=sse&key={model.get('api_key') or ''}"

        total_text = ""
        gm: dict | None = None
        url_meta: dict | None = None
        usage_meta: dict | None = None
        sse_lines = 0
        delta_events = 0

        headers = {"Accept": "text/event-stream"}
        try:
            dbg("gemini_stream_begin", {"model": model.get("id"), "tools": bool(tools_payload), "urls": (len(urls) if isinstance(urls, list) else 0), "request_id": request_id})
        except Exception:
            pass
        try:
            with ai_httpx.stream("POST", sse_url, json=body, headers=headers, timeout=60.0) as resp:
                try:
                    resp.raise_for_status()
                except Exception as e:
                    try:
                        dbg("gemini_stream_http_error", {"status": getattr(resp, "status_code", None), "text": getattr(resp, "text", "")[:512]})
                    except Exception:
                        pass
                    raise e
                # Proper SSE parsing: accumulate events until double newline
                event_buffer = b""
                chunk_count = 0
                for raw_chunk in resp.iter_bytes():
                    chunk_count += 1
                    if not raw_chunk:
                        continue
                    event_buffer += raw_chunk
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

                            # Extract incremental text
                            try:
                                cand = (chunk.get("candidates") or [None])[0] or {}
                                # usage
                                usage_meta = chunk.get("usageMetadata") or usage_meta
                                # grounding metadata
                                gm = cand.get("groundingMetadata") or cand.get("grounding_metadata") or gm
                                url_meta = cand.get("url_context_metadata") or chunk.get("url_context_metadata") or url_meta
                                content = cand.get("content") or {}
                                parts = content.get("parts") or []
                                agg = "".join([p.get("text", "") for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)])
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
                                        if len(buffer) >= min_buffer_length_for_manip:
                                            words = buffer.split(" ")
                                            last_word = words.pop() or ""
                                            buffer = last_word
                                            if words and any(w.strip() for w in words):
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
                        events = event_buffer.split(b"\n\n")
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
                                    # Extract incremental text (same as above)
                                    cand = (chunk.get("candidates") or [None])[0] or {}
                                    usage_meta = chunk.get("usageMetadata") or usage_meta
                                    gm = cand.get("groundingMetadata") or cand.get("grounding_metadata") or gm
                                    url_meta = cand.get("url_context_metadata") or chunk.get("url_context_metadata") or url_meta
                                    content = cand.get("content") or {}
                                    parts = content.get("parts") or []
                                    agg = "".join([p.get("text", "") for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)])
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
                                            if len(buffer) >= min_buffer_length_for_manip:
                                                words = buffer.split(" ")
                                                last_word = words.pop() or ""
                                                buffer = last_word
                                                if words and any(w.strip() for w in words):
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
                set_gemini_metadata(request_id, data)
        except Exception as e:
            try:
                dbg("gemini_metadata_store_error", str(e))
            except Exception:
                pass

    else:
        # xAI using Responses API
        # Build messages array for Responses API
        if is_multimodal and isinstance(clean_prompt, list):
            # Build messages: system/context as plain strings, user content as parts
            msgs: list[ChatCompletionMessageParam] = [
                {"role": "system", "content": SYSTEM_PROMPT},
            ]
            if context:
                msgs.insert(1, {"role": "assistant", "content": context})
            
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
                        # Convert PDF to JPEG images (one per page, max 8 pages at 144 DPI)
                        b64 = part.get("base64")
                        if isinstance(b64, str) and b64:
                            try:
                                pdf_bytes = decode_base64_to_bytes(b64)
                                # Convert first 8 pages to JPEG at 144 DPI
                                jpeg_images_b64 = pdf_bytes_to_page_images_jpeg_b64(pdf_bytes, max_pages=8, dpi=144)
                                # Append each page as an image_url part
                                for img_b64 in jpeg_images_b64:
                                    xai_content.append({
                                        "type": "input_image",
                                        "image_url": f"data:image/jpeg;base64,{img_b64}"
                                    })
                                pdf_count += 1
                                dbg("xai_pdf_to_images", {"pages_converted": len(jpeg_images_b64)})
                            except Exception as e:
                                dbg("xai_pdf_conversion_error", str(e))
                    else:
                        xai_content.append(part)
                if pdf_count > 0:
                    dbg("xai_pdf_conversion", {"count": pdf_count})
            except Exception as e:
                dbg("xai_pdf_conversion_error", str(e))
                xai_content = clean_prompt  # type: ignore[assignment]
            
            msgs.append({"role": "user", "content": xai_content})  # type: ignore[arg-type]
            stream_kwargs = {
                "model": model["id"],
                "input": msgs,
            }
        else:
            # Text-only: send simple string input and use instructions for system prompt
            final_input = f"{context}\n\n{clean_prompt}" if context else clean_prompt  # type: ignore[str-bytes-safe]
            stream_kwargs = {
                "model": model["id"],
                "input": final_input,
                "instructions": SYSTEM_PROMPT,
            }
        
        # Enable xAI search tools (web_search + x_search) for Responses API
        try:
            if tools and models[model_id].get("supports_web_search"):
                for t in tools:
                    if (isinstance(t, dict) and t.get("type") == "web_search") or (isinstance(t, str) and t == "web_search"):
                        stream_kwargs["tools"] = [{"type": "web_search"}, {"type": "x_search"}]
                        break
        except Exception:
            pass

        # Use Responses API for xAI (same as OpenAI)
        with ai.responses.stream(**stream_kwargs) as stream:
            for event in stream:
                # The Responses API emits semantic events. We accumulate text deltas.
                evt_type = getattr(event, "type", None)
                if evt_type in ("response.output_text.delta", "output_text.delta", "response.delta", "message.delta"):
                    delta_text = getattr(event, "delta", "") or getattr(event, "output_text", "") or ""
                    buffer += delta_text

                    if not ttft_logged and delta_text:
                        ttft_ms = int((time.time() - stream_start_ts) * 1000)
                        dbg("TTFT (xAI Responses)", f"{ttft_ms}ms")
                        ttft_logged = True

                    if len(buffer) >= min_buffer_length_for_manip:
                        words = buffer.split(" ")
                        last_word = words.pop() or ""
                        buffer = last_word
                        if words and any(w.strip() for w in words):
                            yield words
                elif evt_type in ("response.error", "error"):
                    # Bubble up errors gracefully by raising after loop ends
                    raise RuntimeError(getattr(event, "error", "stream error"))
                elif evt_type in ("response.completed", "completed"):
                    # Completion marker; we'll flush remaining buffer after loop
                    pass
            # Ensure we read to completion for responses.stream
            try:
                stream.until_done()
            except Exception:
                pass

    # Consume last of buffer
    words = buffer.split(" ")
    yield words


def get_ai_response(
    model_id: ModelId,
    messages: Iterable[ChatCompletionMessageParam],
    tools: list[dict] | None = None,
):
    model = models[model_id]

    # Use secure OpenAI client that implements network hardening playbook
    ai = create_secure_openai_client(
        api_key=model["api_key"],
        base_url=model["base_url"],
    )

    # Prefer Responses API for OpenAI provider; x.ai currently uses Chat Completions-compatible API
    if model["provider"] == "openai":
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
            }
            if system_text:
                create_kwargs["instructions"] = system_text
        else:
            # Fallback: forward messages array directly (e.g., multimodal parts)
            # Convert input_pdf to input_file for any multimodal content
            converted_msgs = []
            try:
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
                                    file_part = {"type": "input_file", "file_data": data_url}
                                    file_name = part.get("file_name")
                                    if file_name:
                                        file_part["filename"] = file_name
                                    else:
                                        file_part["filename"] = "document.pdf"
                                    converted_content.append(file_part)
                                else:
                                    converted_content.append(part)
                            else:
                                converted_content.append(part)
                        converted_msgs.append({**msg, "content": converted_content})
                    else:
                        converted_msgs.append(msg)
            except Exception:
                converted_msgs = msgs
            
            create_kwargs = {
                "model": model["id"],
                "input": converted_msgs,
            }
        try:
            if tools and models[model_id].get("supports_web_search"):
                create_kwargs["tools"] = tools
        except Exception:
            pass

        response = ai.responses.create(**create_kwargs)
        # SDK helper to extract concatenated text
        response_text = getattr(response, "output_text", None) or ""
        if not response_text:
            # Fallback: try to read first output message text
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
    elif model["provider"] == "xai":
        # xAI Responses API (same as OpenAI provider)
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
            }
            if system_text:
                create_kwargs["instructions"] = system_text
        else:
            # Fallback: forward messages array directly (e.g., multimodal parts)
            # Convert input_pdf parts to JPEG images for xAI
            converted_msgs = []
            try:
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
                                    try:
                                        pdf_bytes = decode_base64_to_bytes(b64)
                                        # Convert first 8 pages to JPEG at 144 DPI
                                        jpeg_images_b64 = pdf_bytes_to_page_images_jpeg_b64(pdf_bytes, max_pages=8, dpi=144)
                                        # Append each page as an input_image part
                                        for img_b64 in jpeg_images_b64:
                                            converted_content.append({
                                                "type": "input_image",
                                                "image_url": f"data:image/jpeg;base64,{img_b64}"
                                            })
                                        dbg("xai_pdf_to_images_nonstream", {"pages_converted": len(jpeg_images_b64)})
                                    except Exception as e:
                                        dbg("xai_pdf_conversion_error_nonstream", str(e))
                                else:
                                    converted_content.append(part)
                            else:
                                converted_content.append(part)
                        converted_msgs.append({**msg, "content": converted_content})
                    else:
                        converted_msgs.append(msg)
            except Exception:
                converted_msgs = msgs
            
            create_kwargs = {
                "model": model["id"],
                "input": converted_msgs,
            }
        # Enable xAI search tools (web_search + x_search) for Responses API
        try:
            if tools and models[model_id].get("supports_web_search"):
                for t in tools:
                    if (isinstance(t, dict) and t.get("type") == "web_search") or (isinstance(t, str) and t == "web_search"):
                        create_kwargs["tools"] = [{"type": "web_search"}, {"type": "x_search"}]
                        break
        except Exception:
            pass

        response = ai.responses.create(**create_kwargs)
        # SDK helper to extract concatenated text
        response_text = getattr(response, "output_text", None) or ""
        if not response_text:
            # Fallback: try to read first output message text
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
            # Flatten messages to a single user turn with optional system/context text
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
            final_input = "\n\n".join([t for t in [(system_text or None), (context_text or None), ("\n\n".join(user_chunks) if user_chunks else None)] if t])
        except Exception:
            final_input = ""

        base_url = model.get("base_url") or "https://generativelanguage.googleapis.com"
        url = f"{base_url}/v1beta/models/{model['id']}:generateContent?key={model.get('api_key') or ''}"
        body = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": final_input}],
                }
            ]
        }
        try:
            dbg("gemini_nonstream_begin", {"model": model.get("id"), "body_chars": len(final_input)})
        except Exception:
            pass
        try:
            res = ai_httpx.post(url, json=body, timeout=60.0)
            res.raise_for_status()
            data = res.json()
            cand = (data.get("candidates") or [None])[0] or {}
            content = cand.get("content") or {}
            parts = content.get("parts") or []
            response_text = "".join([p.get("text", "") for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)])
            try:
                dbg("gemini_nonstream_end", {"status": res.status_code, "text_len": len(response_text)})
            except Exception:
                pass
        except Exception:
            response_text = ""

    return response_text


def generate_title(clean_context: str, pii_parameters: dict[str, str]):
    if not clean_context:
        dbg('Gave empty "clean_context", returning placeholder title.')
        return "New Chat"

    title_text = get_ai_response(
        model_id=TITLE_MODEL_ID,
        messages=[
            {
                "role": "system",
                "content": TITLE_SYSTEM_PROMPT,
            },
            {
                "role": "user",
                "content": clean_context,
            },
        ],
    )

    title_text_with_pii = multireplace(title_text, pii_parameters)

    return title_text_with_pii


def generate_summary(clean_context: str):
    """Generate a summary of a longer piece of text, e.g. summarize AI response."""
    summary_text = get_ai_response(
        model_id=SUMMARY_MODEL_ID,
        messages=[
            {
                "role": "system",
                "content": SUMMARY_SYSTEM_PROMPT,
            },
            {
                "role": "user",
                "content": clean_context,
            },
        ],
    )

    return summary_text


def count_tokens(text: str, model_id: ModelId):
    model = models[model_id]

    # OpenAI model tokens can be counted locally
    if model["provider"] == "openai":
        # Prefer specific model encoding; gracefully fall back to modern base encodings
        try:
            enc = tiktoken.encoding_for_model(model_id)
        except Exception:
            try:
                enc = tiktoken.get_encoding("o200k_base")
            except Exception:
                enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text))

    # xAI provides a way to count tokens via API
    if model["provider"] == "xai":
        try:
            res = ai_httpx.post(
                "https://api.x.ai/v1/tokenize-text",
                headers={"Authorization": f"Bearer {XAI_API_KEY}"},
                json={"text": text, "model": model_id},
            )
            return len(res.json()["token_ids"])
        except Exception as e:
            dbg("xAI tokenization failed, using heuristic", e)
            # Heuristic: ~4 chars per token
            return max(1, int(len(text) / 4))

    # Anthropic: use heuristic for token estimation (similar to non-OpenAI fallback)
    if model["provider"] == "anthropic":
        # Heuristic: ~4 characters per token
        return max(1, int(len(text) / 4))

    # Google Gemini: heuristic if local tokenizer not available
    if model["provider"] == "google":
        return max(1, int(len(text) / 4))

    raise ValueError(f"No corresponding model found for model_id: {model_id}")


def calculate_price_for_text(
    text: str,
    type: Literal["input", "output"],
    model_id: ModelId,
):
    if type not in ("input", "output"):
        raise ValueError(f'Incorrect value given for "type": {type}')

    model = models[model_id]
    token_count = count_tokens(text, model_id)
    price = model["input_price" if type == "input" else "output_price"]

    # Price is per 1M tokens
    total_price = token_count / 1_000_000 * price

    return total_price
